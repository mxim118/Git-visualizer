# Git Visualizer: воспроизводимый benchmark (v1.0.0, решения 132–136)

Только инженерный контур, не часть пользовательского приложения. Не запускает полный pytest, не собирает/не устанавливает продукт и не использует реальные репозитории. Измеряется штатная production Qt через UI-сигналы/кнопки, не вызывается искусственный shortcut, который обходит guards/handlers. Изоляция подтверждений и выбора пути относится исключительно к синтетическим fixtures. Инструментация внутри отдельного процесса наблюдает TaskRunner, GitRunner, launcher create/assign/resume, phase spans и heartbeat; она не меняет параметры дочернего Git, Job или проверяемые guards. Физический Windows smoke владельца отдельный от offscreen.

## Подготовка

В PowerShell из корня проекта, **только на своей контрольной машине**. Нужен установленный current Git, полный официальный MinGit 2.23.0.windows.1 x64 (архив SHA-256 8f65208f92c0b4c3ae4c0cf02d4b5f6791d539cd1a07b2df62b7116467724735), существующая .venv с PySide6/pytest и при локальном LFS positive — уже установленный доверенный LFS 3.8.1. Инструмент не скачивает и не устанавливает внешние программы. Указать абсолютный путь к локальному, распакованному проверенному MinGit. Для cold не очищаем OS disk cache. Не выключать защиту Windows, не менять режим питания, не запускать одновременно pytest, сборки и другие измерения.

~~~powershell
$project = (Get-Location).Path
$sha = '562effe7118e33962e0d3ef1c37b54a879c46296'
$root = Join-Path (Split-Path -Parent $project) ("gv-benchmark-" + [guid]::NewGuid().ToString("N"))
$drive = (Get-Item (Split-Path -Parent $project)).PSDrive
if ($drive.Free -lt 10GB -or (Test-Path -LiteralPath $root)) { throw 'Preflight free space/root failed' }
New-Item -ItemType Directory -Path $root -ErrorAction Stop | Out-Null
Set-Content -LiteralPath "$root\.gv-benchmark-root" -Value 'git-visualizer-benchmark-v1' -Encoding ascii
foreach ($d in @('fixtures','reports','temp','home','home\AppData\Roaming','home\AppData\Local','qsettings','cache','baseline')) {
    New-Item -ItemType Directory -Path "$root\$d" -Force | Out-Null
}
# Export precisely the accepted baseline into the private disposable directory.
git archive --format=tar --output="$root\baseline.tar" $sha
if ($LASTEXITCODE -ne 0) { throw 'Baseline export failed' }
tar -xf "$root\baseline.tar" -C "$root\baseline"
if ($LASTEXITCODE -ne 0) { throw 'Baseline extraction failed' }
Remove-Item -LiteralPath "$root\baseline.tar"
$env:GV_BENCH_ROOT = $root
$env:GV_BENCH_CURRENT_GIT = 'C:\Program Files\Git\cmd\git.exe'
$env:GV_BENCH_OLD_GIT = '<absolute path to extracted verified MinGit>\cmd\git.exe'
& $env:GV_BENCH_CURRENT_GIT --version
& $env:GV_BENCH_OLD_GIT --version
$env:HOME = "$root\home"; $env:USERPROFILE = $env:HOME
$env:APPDATA = "$env:HOME\AppData\Roaming"; $env:LOCALAPPDATA = "$env:HOME\AppData\Local"
$env:TEMP = "$root\temp"; $env:TMP = $env:TEMP
$env:XDG_CONFIG_HOME = "$root\qsettings"; $env:XDG_CACHE_HOME = "$root\cache"
$env:GIT_CONFIG_GLOBAL = "$env:HOME\.gitconfig"; $env:GIT_CONFIG_NOSYSTEM = '1'
$env:GIT_TERMINAL_PROMPT = '0'; $env:PYTHONDONTWRITEBYTECODE = '1'; $env:PYTHONUTF8 = '1'
$py = "$project\.venv\Scripts\python.exe"
& $py -X utf8 -B tests\benchmarks\generate_fixtures.py
if ($LASTEXITCODE -ne 0) { throw 'Fixture failed; do not time incomplete data' }
& $py -X utf8 -B tests\benchmarks\run_series.py --root $root --source "$root\baseline\src" --sha $sha --prefix baseline --part all
if ($LASTEXITCODE -ne 0) { throw 'Benchmark failed; preserve log and classify' }
& $py -X utf8 -B tests\benchmarks\summarize.py --root $root --prefix baseline --output "$root\reports\BASELINE.json"
~~~

В генераторе фиксированный seed/времена/author, full refs, bare, 10/50 tracking pairs, verified native counts обеих Git, search oracle точной 100-строчной страницы, Diff bytes и полный граф до 1000, оба linked (100 unstaged +20 staged disjoint). Малые writer fixtures S и S-submodule копируются для каждого повторения (без hardlink); L/M активные read-файлы общие только внутри одной серии, при local refresh меняется ровно один синтетический файл и восстанавливаются его исходные bytes/status вне измерения. Состояние двух linked подтверждается в реальном UI (отдельно clean и dirty, корректный common-dir и draft). Cap 5 GiB/30 минут подготовки, предварительно 10 GiB места. Harness не кладёт сырые результаты в продуктовый рабочий каталог. Путь baseline import проверяется после импорта, версия Git — по реальному executable в PATH.

R100-01: 1 warmup +10 измеренных hot проходов current, 1+3 MinGit, 6 новых cold процессов (три L/open и три new linked/open); 3 lifecycle calibration +24 cycles. Серии выполняются последовательно. Ждать истинной готовности модели, guard, post-check, в том числе production background refresh, если он начался; не смешивать включённый refresh с diagnostic-off (отдельный параметр qt_routes.py --diagnostic, не применять к acceptance). В каждом измерении native oracle проверяется после окна времени, не включается в latency. Непредставительный или прерванный ряд не надо заменять отдельными удачными измерениями: причина и исходная запись остаются в reports. Cold wall от запуска child до метки COLD_READY, runtime wall отдельно до завершения процесса; exact import/source и явный путь бинаря.

R100-02/05: использовать тот же runner/fixtures и одинаковые настройки. Для matched A/B (baseline и кандидат с собственной проверенной исходной точкой) можно передать в run_series.py параметры --candidate-source <candidate src> и --candidate-sha <точный SHA>. Это запускает два отдельных постоянных Qt процесса, по одному прогреву каждого (warmup rep=0), затем чередует A/B и B/A 10 hot/current и 3 old. Только один процесс выполняет UI-маршруты в любой момент, второму передаётся GO после закрытия окон и готовности предыдущего; peer ждёт в stdin. Измеренное active wall каждого повтора отдельно, общий runtime сравнения без двойного подсчёта idle. Эти парные результаты относятся к отдельному matched сравнению, **не смешивать** с исходной baseline one-process series; обе исходные точки повторно измерены на общем режиме. Cold и lifecycle также выполняются отдельно. Привязка фактического src к заявленному SHA обязательна.

## Независимая диагностика ресурсов

При обнаруженной retention запускается отдельно lifecycle_probe.py с --mode shell и --mode tab, в том же изолированном окружении и точном GV_BENCH_SOURCE. Он без TaskRunner/Git profiler, с общей QSettings, выполняет 3 calibration и 24 цикла, drain/gc/35s idle; считает слабые ссылки на закрытые pane/shell/runner, действительность C++ wrapper, handles/threads/private/working set. Это дополнительная диагностика причины, не замена lifecycle gate; отчёты пишутся в reports.

## Manifest финальной проверки

После benchmark, не одновременно с ним:

~~~powershell
& $py -X utf8 -B -m pytest --collect-only -q -p no:cacheprovider | Set-Content -Encoding utf8 "$root\reports\nodeids-current.txt"
& $py -X utf8 -B tests\benchmarks\inventory.py --root $project --collection "$root\reports\nodeids-current.txt" --output "$root\reports\MIN-GIT-MATRIX.tsv"
~~~

Матрица conservative applicability: real integration/GUI (native_old) и shared runner/guard/compatibility units (compat_unit; это не утверждение о native Git в каждом unit) остаются применимыми, explicit MinGit executable opt-ins отдельно, явно доказанные pure logic/mock и Windows/modern-only — с причиной. Перед финальным запуском пересобрать collection, сверить именно все применимые узлы, 34 old-only и историческое покрытие; actual pass/skip/failure.tsv и точный tested SHA дополнить после запуска, не выдавать pending за pass. Modern fixture в explicit old test идёт отдельно от испытуемого Git 2.23. Только финальный R100-05 выполняет весь pytest current.

## Данные и очистка

Reports: fixture manifest с синтетическими OID, oracle, count и bytes; raw JSONL с отдельным rep/variant/label/source, wall, Git children/union, nested phase/timing, queue/worker/apply, heartbeat, handles/private/working set, actual failures; runs.jsonl с child wall/cold; сводка; рабочие логи локальны, без пользовательского содержимого. Не складывать перехлёст intervals и не использовать неполный ряд как измеренный budget. Не публиковать реальные пути/remote/config/env/credential. Физическую серию владельца выполнять отдельно по ручной инструкции, если не выполнена — pending.

После сохранения необходимой evidence пользователь закрывает все benchmark окна и проверяет отсутствие активных процессов. Удалять только созданный выше $root после проверки точного resolved пути, marker, принадлежности родительскому workspace и отсутствия reparse points; если reparse присутствуют, остановиться, проверить их принадлежность, удалить только собственные reparse targets через unlink без следования, затем повторно проверить. Не удалять исходный проект, .venv, dist, docs, теги и установки пользователя.


For the coordinated A/B use an exact exported candidate commit/tree with
`run_series.py --candidate-source <candidate/src> --candidate-sha <tree-or-commit>`.
Both persistent runtimes take their own warmup and alternating measured runs
(10 current, 3 old), then independent cold and lifecycle processes.
Use `summarize.py --matched --prefix <same-prefix>` to retain both peers,
raw medians/p95 and absolute gates. Peer wall times include idle intervals;
do not add them together as real elapsed time. The launcher instrumentation
supports both the original Toolhelp/Popen and the primary-handle adapter
without changing action, oracle, default auto-refresh, or readiness semantics.
