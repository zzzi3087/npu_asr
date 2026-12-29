"""Interface language packs: display text is looked up, never written into the UI code.

Source strings stay Chinese (they are the pack keys).  A pack is a JSON file in
``resources/lang/<code>.json`` mapping a source string to its translation; a
missing entry falls back to the source string so the interface never breaks.
"""
import json
from pathlib import Path

from app_paths import RESOURCE_DIR

LANGUAGES=[('zh','简体中文'),('en','English'),('de','Deutsch'),('fr','Français'),
    ('it','Italiano'),('ru','Русский'),('ja','日本語'),('ko','한국어')]
DEFAULT_LANGUAGE='zh'
PACK_DIR=Path(RESOURCE_DIR)/'lang'

_current=DEFAULT_LANGUAGE
_pack={}
_missing=set()


def pack_path(code):
    return PACK_DIR/f'{code}.json'


def load_pack(code):
    path=pack_path(code)
    if not path.is_file():return {}
    try:
        data=json.loads(path.read_text('utf-8-sig'))
    except (ValueError,OSError):return {}
    if not isinstance(data,dict):return {}
    return {str(key):str(value) for key,value in data.items() if isinstance(value,str)}


def set_language(code):
    """Switch the active pack; unknown codes fall back to the source language."""
    global _current,_pack
    _current=code if code in {value for value,_ in LANGUAGES} else DEFAULT_LANGUAGE
    _pack={} if _current==DEFAULT_LANGUAGE else load_pack(_current)
    _missing.clear()
    return _current


def apply_saved_language():
    """Load the pack chosen in settings before any UI module builds its text."""
    from app_paths import DATA
    try:
        saved=json.loads((Path(DATA)/'settings.json').read_text('utf-8-sig'))
    except (OSError,ValueError):
        saved={}
    return set_language(saved.get('ui_language',DEFAULT_LANGUAGE) if isinstance(saved,dict) else DEFAULT_LANGUAGE)


def current_language():
    return _current


def missing_keys():
    """Source strings that the active pack does not translate yet."""
    return set(_missing)


def tr(text):
    """Return the active language's text for a source string."""
    if not isinstance(text,str) or not text or _current==DEFAULT_LANGUAGE:
        return text
    value=_pack.get(text)
    if value is None:
        _missing.add(text);return text
    return value


apply_saved_language()
