"""Independent Git LFS pointer overview and strictly local materialization."""
from git_visualizer.localization import tr
from pathlib import Path
from contextlib import ExitStack
import os
import re
from time import monotonic

from git_visualizer.domain.models.lfs import (
    ENTRY_LIMIT, METADATA_LIMIT, PAYLOAD_LIMIT, POINTER_LIMIT,
    LFSClient, LFSDetail, LFSEntry, LFSOverview, parse_pointer,
)
from git_visualizer.domain.models.worktree_file import ProtectedFileError as Refusal

from .git_errors import GitError
from .git_runner import GitRunner
from .protected_file import (
    _handle, _pinned, checked_target, optional_file, replace_from_stream, stream_file, stream_header,
)
from .replay_safety import local_environment, validate_path
from .repository_location import read_location
from .snapshot import LocalObjectReader

_OID = re.compile(rb"[0-9a-f]{40}(?:[0-9a-f]{24})?")
_STAGE = re.compile(rb"(100644|100755|120000|160000) ([0-9a-f]{40}(?:[0-9a-f]{24})?) ([0-3])")
_VERSION = re.compile(rb"git-lfs/([0-9]+\.[0-9]+\.[0-9]+)(?: \([^\r\n]{1,250}\))?\r?\n?")


class Deadline:
    def __init__(self, *, live=lambda: True, seconds=120):
        self.end = monotonic() + seconds
        self.live = live
        self.committed = False

    def check(self):
        if monotonic() >= self.end:
            raise Refusal(tr('Истекло время локальной проверки LFS.'))
        if not self.committed and not self.live():
            raise Refusal(tr('Локальная операция LFS отменена.'))

    def remaining(self):
        self.check()
        return max(.001, self.end - monotonic())

    def claim(self):
        self.check()
        self.committed = True


class _BoundedRunner:
    def __init__(self, runner, deadline):
        self.runner, self.deadline = runner, deadline

    def run_bytes(self, args, **kwargs):
        kwargs["timeout"] = min(kwargs.get("timeout") or 15, self.deadline.remaining())
        self.deadline.check()
        return self.runner.run_bytes(args, **kwargs)

    def run(self, args, **kwargs):
        kwargs["timeout"] = min(kwargs.get("timeout") or 15, self.deadline.remaining())
        self.deadline.check()
        return self.runner.run(args, **kwargs)


def _records(raw):
    if not raw:
        return []
    if not raw.endswith(b"\0"):
        raise Refusal(tr('Git вернул неполные NUL-записи.'))
    return raw[:-1].split(b"\0")


def parse_index(raw):
    result = {}
    for row in _records(raw):
        header, tab, path = row.partition(b"\t")
        match = _STAGE.fullmatch(header)
        if not tab or not match or not path:
            raise Refusal(tr('Git вернул неоднозначные стадии индекса.'))
        values = result.setdefault(path, [])
        stage = int(match[3])
        if len(result) > ENTRY_LIMIT or sum(1 for v in values if v[2]==stage):
            raise Refusal(tr('Слишком много путей или конфликтующих записей.'))
        values.append((match[1], match[2], stage))
    if any(len(values)>1 and any(v[2]==0 for v in values) for values in result.values()):
        raise Refusal(tr('Неоднозначные стадии индекса.'))
    return result


def parse_attrs(raw, paths):
    fields = _records(raw)
    if len(fields) != 3 * len(paths):
        raise Refusal(tr('Git не подтвердил filter каждого пути.'))
    result = []
    for i, path in enumerate(paths):
        found, attr, value = fields[i*3:i*3+3]
        if found != path or attr != b"filter":
            raise Refusal(tr('Не совпадают пути ответа check-attr.'))
        if value == b"lfs":
            result.append(path)
    return result


def _batch_sizes(raw, oids):
    rows = raw.split(b"\n")
    if len(rows) != len(oids)+1 or rows[-1]:
        raise Refusal(tr('Неполный ответ batch-check.'))
    sizes = {}
    for row, oid in zip(rows, oids):
        fields = row.split(b" ")
        if fields == [oid, b"missing"]:
            sizes[oid] = None
        elif (len(fields)==3 and fields[0]==oid and fields[1]==b"blob"
                and re.fullmatch(rb"(0|[1-9][0-9]{0,18})",fields[2])):
            sizes[oid] = int(fields[2])
        else:
            raise Refusal(tr('Git вернул неожиданный тип объекта.'))
    return sizes


def _batch_blobs(raw, sizes):
    pos, result = 0, {}
    for oid, size in sizes.items():
        expected = oid+b" blob "+str(size).encode("ascii")+b"\n"
        if raw[pos:pos+len(expected)] != expected:
            raise Refusal(tr('Blob изменился между batch-check и batch.'))
        start = pos+len(expected)
        end = start+size
        if raw[end:end+1] != b"\n":
            raise Refusal(tr('Неполный ответ batch.'))
        result[oid] = raw[start:end]
        pos = end+1
    if pos != len(raw):
        raise Refusal(tr('Лишние байты в batch.'))
    return result


def _trusted_executable():
    # Only the standard, administrator-installed Git for Windows location.
    # Neither a repository's git-lfs.exe nor any PATH entry is a candidate.
    from ctypes import windll, create_unicode_buffer
    if os.name != "nt":
        return None
    buf = create_unicode_buffer(32768)
    if windll.shell32.SHGetFolderPathW(None, 0x26, None, 0, buf) != 0:
        return None
    root = Path(buf.value)
    return root / "Git" / "cmd" / "git-lfs.exe" if root.is_absolute() else None


def client_probe(runner, deadline):
    try:
        path = _trusted_executable()
        if path is None:
            return LFSClient(reason=tr('Доверенный Git LFS не найден.'))
        with _pinned(path) as (k, _, _), _handle(k, path, stable=True, installed_executable=True):
            result = GitRunner(str(path), journal=runner.journal).run_bytes(["version"], cwd=path.parent,
                timeout=min(5, deadline.remaining()), max_bytes=1024, environment=local_environment())
        match = _VERSION.fullmatch(result.stdout)
        if result.stderr or not match:
            return LFSClient(reason=tr('Версия доверенного клиента не подтверждена.'))
        version = match[1].decode("ascii")
        return LFSClient(version=version, compatible=version=="3.8.1",
                         reason="" if version=="3.8.1" else tr('Эта версия поддерживает только обзор.'))
    except (OSError, ValueError, GitError):
        return LFSClient(reason=tr('Доверенный Git LFS недоступен.'))


def _require_local_volume(path):
    if os.name!="nt" or not path.is_absolute() or path.drive.startswith("\\\\"):
        raise Refusal(tr('Поддерживается только доказанный локальный том Windows.'))
    import ctypes
    from ctypes import wintypes
    drive=ctypes.windll.kernel32.GetDriveTypeW
    drive.argtypes=[wintypes.LPCWSTR]
    drive.restype=wintypes.UINT
    if drive(path.anchor) not in (2,3):  # removable/fixed local volume
        raise Refusal(tr('Сетевой или неподтверждённый том недоступен для LFS.'))


def _normal(path, *, missing=False, directory=False):
    import stat
    try:
        info=path.lstat()
    except FileNotFoundError:
        if missing:
            return False
        raise
    if (getattr(info,"st_file_attributes",0)&0x400 or
            not (stat.S_ISDIR(info.st_mode) if directory else
                 stat.S_ISREG(info.st_mode) and info.st_nlink==1)):
        raise Refusal(tr('Метаданные или путь содержат ссылку/особый файл.'))
    return True


class LFSStorage:
    def __init__(self, runner, location):
        self.runner, self.location = runner, location
        self.root = location.worktree.path

    def _markers(self, deadline):
        from .git_repository import GitRepository
        return GitRepository(_BoundedRunner(self.runner, deadline), self.root).has_operation_markers()

    def _reader(self, deadline):
        for directory in (self.root,self.location.git_dir.path,self.location.common_dir.path):
            _require_local_volume(directory)
        env = local_environment()
        bound = _BoundedRunner(self.runner, deadline)
        # Do not expand unverified includes or invoke an external fsmonitor on
        # ls-files. Config names only: never disclose a token or config value.
        r=bound.run_bytes(["config","--no-includes","--null","--name-only","--list"], cwd=self.root,
                         max_bytes=1024*1024, timeout=10, environment=env)
        rows = [n.lower() for n in _records(r.stdout)]
        if r.stderr or any(n.startswith((b"include.",b"includeif.")) or n in
                (b"core.fsmonitor",b"core.attributesfile",b"core.worktree") for n in rows):
            raise Refusal(tr('Не доказано безопасное локальное чтение индекса/атрибутов.'))
        default_attributes=Path(os.environ.get("XDG_CONFIG_HOME") or Path.home()/".config")
        _require_local_volume(default_attributes)
        if not default_attributes.is_absolute() or default_attributes.drive.startswith("\\\\"):
            raise Refusal(tr('Не подтверждён локальный каталог атрибутов.'))
        for directory in [*reversed(default_attributes.parents),default_attributes,default_attributes/"git"]:
            _normal(directory,missing=True,directory=True)
        _normal(default_attributes/"git"/"attributes",missing=True)
        for directory in (self.location.common_dir.path, self.location.git_dir.path):
            _normal(directory/"info", directory=True, missing=True)
            _normal(directory/"info"/"attributes", missing=True)
        return LocalObjectReader(bound,self.root,15), rows

    def _read(self, reader, args, limit=METADATA_LIMIT, stdin=None):
        out = reader.run(args, limit=limit, stdin_data=stdin)
        if out.stderr:
            raise Refusal(tr('Git не подтвердил локальное состояние.'))
        return out.stdout

    def _paths(self, reader, *, path=None):
        args=["ls-files","--stage","-z"]
        if path is not None:
            args=["--literal-pathspecs",*args,"--",path]
        raw=self._read(reader,args)
        index=parse_index(raw)
        if path is not None and any(p!=path.encode("utf-8") for p in index):
            raise Refusal(tr('Git вернул другой путь.'))
        return index

    def _attrs(self, reader, paths):
        if not paths:
            return []
        raw=self._read(reader,["check-attr","--cached","-z","--stdin","filter"],stdin=b"\0".join(paths)+b"\0")
        return parse_attrs(raw,paths)

    def _blobs(self, reader, oids):
        if not oids:
            return {}
        size=self._read(reader,["cat-file","--batch-check"],stdin=b"\n".join(oids)+b"\n")
        sizes=_batch_sizes(size,oids)
        small={oid:n for oid,n in sizes.items() if n is not None and n<=POINTER_LIMIT}
        if sum(small.values())+len(oids)*128>METADATA_LIMIT:
            raise Refusal(tr('Объём метаданных LFS превышает 8 МиБ.'))
        blobs={}
        # Limit the in-flight response; avoid one process per path.
        items=list(small.items())
        for offset in range(0,len(items),256):
            subset=dict(items[offset:offset+256])
            output=self._read(reader,["cat-file","--batch"],limit=512*1024,stdin=b"\n".join(subset)+b"\n")
            blobs.update(_batch_blobs(output,subset))
        return {oid:(blobs.get(oid), tr('Объект отсутствует') if sizes[oid] is None else
                     tr('Blob превышает 1 КиБ') if sizes[oid]>POINTER_LIMIT else "") for oid in oids}

    def overview(self, deadline):
        client=client_probe(self.runner,deadline)
        reader,_=self._reader(deadline)
        index=self._paths(reader)
        selected=self._attrs(reader,list(index))
        oids=list(dict.fromkeys(entries[0][1] for p in selected if
                      len(entries:=index[p])==1 and entries[0][2]==0 and entries[0][0] in (b"100644",b"100755")))
        blobs=self._blobs(reader,oids)
        entries=[]
        budget=0
        for raw in selected:
            deadline.check()
            try:
                path=validate_path(raw)
            except (ValueError,GitError):
                # A nonrepresentable path cannot be a selectable write target.
                path=raw.decode("utf-8","replace")
                entries.append(LFSEntry(path=path,issue=tr('Неподдерживаемый путь.')))
                continue
            stages=index[raw]
            if len(stages)!=1 or stages[0][2]!=0:
                entry=LFSEntry(path=path,issue=tr('Конфликт стадий.'))
            elif stages[0][0] not in (b"100644",b"100755"):
                entry=LFSEntry(path=path,issue=tr('Не обычный файл в индексе.'))
            else:
                mode,oid,_=stages[0]
                data,issue=blobs[oid]
                pointer=None
                if data is not None:
                    try:
                        pointer=parse_pointer(data)
                    except Refusal as e:
                        issue=str(e)
                entry=LFSEntry(path=path,blob=oid.decode("ascii"),mode=mode.decode("ascii"),pointer=pointer,issue=issue)
            entries.append(entry)
            budget+=len(raw)+len(entry.blob)+len(entry.issue.encode("utf-8"))+len(entry.pointer.raw if entry.pointer else b"")+128
            if budget>METADATA_LIMIT:
                raise Refusal(tr('LFS-метаданные превышают 8 МиБ.'))
        return LFSOverview(location=self.location,client=client,entries=tuple(entries))

    def _ordinary(self, names, reader):
        git=self.location.git_dir.path
        if git != self.location.common_dir.path or git != self.root/".git":
            raise Refusal(tr('Нестандартный/linked checkout: доступен только обзор.'))
        _normal(git,directory=True)
        if read_location(reader.runner, self.root) != self.location:
            raise Refusal(tr('Физический репозиторий изменился.'))
        if (_normal(self.root/".lfsconfig",missing=True) or self._paths(reader,path=".lfsconfig") or
                self._read(reader,["--literal-pathspecs","ls-tree","-z","HEAD","--",".lfsconfig"])):
            raise Refusal(tr('Нестандартная .lfsconfig: только обзор.'))
        if any(n in (b"core.splitindex",b"core.sparsecheckout",b"index.sparse") for n in names):
            raise Refusal(tr('Особый индекс: только обзор.'))
        if any(n.startswith((b"lfs.",b"extensions.",b"remote.")) and
                (n.startswith((b"lfs.",b"extensions.")) or b".promisor" in n or b".partialclonefilter" in n)
                for n in names):
            raise Refusal(tr('LFS storage, расширения или partial clone не подтверждены.'))
        _normal(git/"objects",directory=True)
        _normal(git/"objects"/"info",directory=True)
        if _normal(git/"objects"/"info"/"alternates",missing=True):
            raise Refusal(tr('Альтернативное хранилище объектов не разрешено.'))
        _normal(git/"objects"/"pack",directory=True)
        if any(p.name.endswith(".promisor") for p in (git/"objects"/"pack").iterdir()):
            raise Refusal(tr('Promisor storage: только обзор.'))
        if _normal(git/"index.lock",missing=True):
            raise Refusal(tr('Индекс занят внешней операцией.'))

    def _metadata(self, reader, deadline):
        git=self.location.git_dir.path
        proofs=tuple(stream_file(git/name,limit=METADATA_LIMIT,check=deadline.check)
                     for name in ("HEAD","index","config"))
        head=self._read(reader,["rev-parse","--verify","HEAD"],128).removesuffix(b"\n")
        if not _OID.fullmatch(head):
            raise Refusal(tr('HEAD не подтверждён.'))
        return proofs,head

    def _match(self, reader, entry):
        raw=entry.path.encode("utf-8")
        actual=self._paths(reader,path=entry.path)
        if actual != {raw:[(entry.mode.encode("ascii"),entry.blob.encode("ascii"),0)]}:
            raise Refusal(tr('Стадия индекса изменилась.'))
        if self._attrs(reader,[raw]) != [raw]:
            raise Refusal(tr('Атрибут filter=lfs изменился.'))
        oid=entry.blob.encode("ascii")
        data,_=self._blobs(reader,[oid])[oid]
        if data != entry.pointer.raw:
            raise Refusal(tr('Pointer в индексе изменился.'))
        expected=entry.mode.encode("ascii")+b" blob "+oid+b"\t"+raw+b"\0"
        if self._read(reader,["--literal-pathspecs","ls-tree","-z","HEAD","--",entry.path])!=expected:
            raise Refusal(tr('HEAD и индекс не содержат один и тот же pointer.'))

    def _cache(self, pointer):
        return checked_target(self.location.common_dir.path,
            f"lfs/objects/{pointer.oid[:2]}/{pointer.oid[2:4]}/{pointer.oid}")

    def detail(self, entry, deadline):
        def answer(state, reason="", **kw):
            return LFSDetail(location=self.location,entry=entry,state=state,reason=reason,**kw)
        pointer=entry.pointer
        if pointer is None or entry.issue:
            return answer(tr('Не проверено'),entry.issue or tr('Неподтверждённый pointer.'))
        try:
            _require_local_volume(self.root)
            validate_path(entry.path.encode("utf-8"))
            path=checked_target(self.root,entry.path)
        except (ValueError,GitError):
            return answer(tr('Не проверено'),tr('Неоднозначный путь.'))
        try:
            parents,proof=optional_file(path,limit=POINTER_LIMIT)
        except (ValueError,OSError) as exc:
            # Large materialized targets cannot be read in the small-file
            # branch; only this explicitly selected file may be hashed.
            try:
                path=checked_target(self.root,entry.path)
                if pointer.size<=PAYLOAD_LIMIT:
                    header=stream_header(path)
                    if header[1][1]==pointer.size:
                        payload=stream_file(path,limit=pointer.size,check=deadline.check)
                        if payload.sha256==pointer.oid:
                            return answer(tr('Материализован'),tr('Размер и SHA-256 подтверждены.'))
            except (ValueError,OSError):
                pass
            return answer(tr('Не проверено'),tr('Файл отсутствует, изменён или небезопасен.'))
        if proof is None:
            return answer(tr('Не проверено'),tr('Файл отсутствует. Создание запрещено.'))
        if proof.data!=pointer.raw:
            if len(proof.data)==pointer.size:
                import hashlib
                if hashlib.sha256(proof.data).hexdigest()==pointer.oid:
                    return answer(tr('Материализован'),tr('Размер и SHA-256 подтверждены.'))
            return answer(tr('Не проверено'),tr('Рабочий файл не совпадает с pointer.'))
        try:
            if pointer.size>PAYLOAD_LIMIT:
                raise Refusal(tr('Размер payload превышает 256 МиБ.'))
            reader,names=self._reader(deadline)
            self._ordinary(names,reader)
            self._match(reader,entry)
            if self._markers(deadline) or any(v[2] for vs in self._paths(reader).values() for v in vs):
                raise Refusal(tr('Активная Git-операция или конфликт индекса.'))
            metadata=self._metadata(reader,deadline)
            cache=stream_header(self._cache(pointer))
            if cache[1][1]!=pointer.size:
                raise Refusal(tr('Размер локального payload не соответствует pointer.'))
            probe=client_probe(self.runner,deadline)
            if not probe.compatible:
                raise Refusal(probe.reason)
            return answer(tr('Указатель'),tr('Локальный payload найден; SHA-256 проверяется при восстановлении.'),
                          ready=True,target=proof,metadata=metadata,cache=cache)
        except FileNotFoundError:
            return answer(tr('Нет локальных данных'),tr('Стандартный локальный cache отсутствует.'))
        except (OSError,GitError,ValueError) as e:
            return answer(tr('Указатель'),str(e) if isinstance(e,Refusal) else tr('Безопасность локального восстановления не подтверждена.'))

    def restore(self, detail, deadline, claim):
        if detail.location!=self.location or not detail.ready or not detail.target:
            raise Refusal(tr('Требуется свежая подтверждённая проверка файла.'))
        fresh=self.detail(detail.entry,deadline)
        if fresh!=detail:
            raise Refusal(tr('Состояние pointer, metadata, cache или клиента изменилось.'))
        entry=detail.entry
        pointer=entry.pointer
        path=checked_target(self.root,entry.path)
        def verify():
            reader,names=self._reader(deadline)
            self._ordinary(names,reader)
            self._match(reader,entry)
            if self._markers(deadline) or self._metadata(reader,deadline)!=detail.metadata:
                raise Refusal(tr('HEAD, индекс, config или Git-операция изменились.'))
        def late():
            verify()
            if not client_probe(self.runner,deadline).compatible:
                raise Refusal(tr('Версия доверенного LFS изменилась.'))
        def authorize():
            claim()
            deadline.claim()
        try:
            # Hold ordinary metadata against writes/deletes until the
            # proven local replacement returns; Git readers can still read.
            with ExitStack() as stack:
                for name in ("HEAD","index","config"):
                    k,_,_=stack.enter_context(_pinned(self.location.git_dir.path/name))
                    stack.enter_context(_handle(k,self.location.git_dir.path/name,stable=True))
                verify()
                payload=replace_from_stream(path,detail.target,self._cache(pointer),detail.cache,
                    size=pointer.size,digest=pointer.oid,limit=PAYLOAD_LIMIT,check=deadline.check,validate=late,authorize=authorize)
                try:
                    verify()
                except (OSError,GitError,ValueError) as error:
                    raise Refusal(tr('Payload записан, но итоговый HEAD/индекс/config не подтверждён. Проверьте вручную.')) from error
        except OSError as e:
            raise Refusal(tr('Локальный payload недоступен или Windows отклонила запись.')) from e
        try:
            verify()
            if stream_header(self._cache(pointer))!=detail.cache:
                raise Refusal(tr('Cache изменился после записи.'))
        except (OSError,GitError,ValueError) as e:
            raise Refusal(tr('Payload записан, но metadata/cache изменились или итог не подтверждён. Проверьте вручную.')) from e
        return LFSDetail(location=self.location,entry=entry,state=tr('Материализован'),
                         reason=tr('Подтверждены {0} байт и SHA-256; индекс не изменён.', payload.size))
