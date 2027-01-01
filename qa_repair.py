"""Compatibility wrapper for qa.qa_repair."""
import sys as _sys

from qa import qa_repair as _impl

if __name__ == "__main__":
    _rc = _impl.main()
    _sys.exit(_rc if isinstance(_rc, int) else 0)
else:
    _sys.modules[__name__] = _impl
