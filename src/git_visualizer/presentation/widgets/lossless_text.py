"""Reversible Qt plain-text display of source separators."""
def display_text(text):
    # QTextDocument itself uses U+2028/U+2029; distinguish these source
    # characters from actual LF without altering NBSP or literal brackets.
    return text.replace("⟦", "⟦⟦").replace("\u2028", "⟦LS⟧").replace("\u2029", "⟦PS⟧")


def source_text(widget):
    import re
    return re.sub(r"⟦⟦|⟦LS⟧|⟦PS⟧", lambda m: {"⟦⟦":"⟦", "⟦LS⟧":"\u2028", "⟦PS⟧":"\u2029"}[m[0]],
                  widget.document().toRawText().replace("\u2029", "\n"))
