"""Project-level locale formats.

Django's built-in ``ar`` formats use a comma decimal separator and a dot
thousands separator. The rest of this project (money filter, IMask inputs,
exports) uses Western digits with ``1,234.56`` grouping, so the Arabic formats
are overridden here to keep every surface consistent.
"""
