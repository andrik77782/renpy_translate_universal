"""Compatibility wrapper for qa.qa_judge."""
import sys as _sys

from qa import qa_judge as _impl

if __name__ == "__main__":
    _sys.exit(_impl.main())
else:
    _sys.modules[__name__] = _impl
