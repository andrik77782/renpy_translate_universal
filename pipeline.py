"""Backward-compatible CLI and import facade for the renpy_tl packages."""
import sys as _sys
import types as _types

from renpy_tl import bank as _bank
from renpy_tl import build as _build
from renpy_tl import canonical as _canonical
from renpy_tl import cli as _cli
from renpy_tl import common as _common
from renpy_tl import extract as _extract
from renpy_tl import llm as _llm
from renpy_tl import manifest as _manifest
from renpy_tl import lore as _lore
from renpy_tl import lore_audit as _lore_audit
from renpy_tl import parser as _parser
from renpy_tl import qa as _qa
from renpy_tl import validator as _validator

_MODULES = (_common, _extract, _parser, _llm, _manifest, _lore, _bank, _lore_audit, _qa, _validator, _build, _canonical, _cli)
for _module in _MODULES:
    for _name, _value in vars(_module).items():
        if not _name.startswith("__"):
            globals()[_name] = _value


class _CompatModule(_types.ModuleType):
    """Forward legacy monkeypatches to the module that owns the implementation."""

    def __setattr__(self, name, value):
        super().__setattr__(name, value)
        if name.startswith("__"):
            return
        for module in _MODULES:
            if name in vars(module):
                setattr(module, name, value)


_sys.modules[__name__].__class__ = _CompatModule

if __name__ == "__main__":
    _cli.main()
