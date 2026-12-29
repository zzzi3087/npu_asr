"""Compatibility layer for public builds; no built-in glossary data ships here."""
import math
import re
import uuid

_CONTROL_TAGS = ('<|im_start|>', '<|im_end|>', '<|audio', '<asr_text>', '<|endoftext|>')
_ALLOWED_ID = re.compile(r'^[A-Za-z0-9_-]{1,80}$')


def default_domain_bias():
    return {
        'active': 'general',
        'translation_enabled': False,
        'parakeet': False,
        'parakeet_v3': False,
        'qwen': False,
        'mega': False,
        'strength': 1.2,
        'profiles': [
            {
                'id': 'general',
                'name': 'General',
                'background': '',
                'terms': [],
                'preferred_names': {},
            }
        ],
    }


def _has_control_tag(text):
    return any(tag in text for tag in _CONTROL_TAGS)


def normalize_domain_bias(value=None, strict=False):
    """Preserve valid custom vocabulary from older/private builds without applying it.

    Only known schema fields are retained so arbitrary keys or secrets can never
    pass through configuration validation, exports, or queue snapshots.
    """
    try:
        if value is None:
            return default_domain_bias()
        if not isinstance(value, dict):
            raise ValueError('Domain configuration must be a JSON object')
        result = default_domain_bias()
        for key in ('parakeet', 'parakeet_v3', 'qwen', 'mega', 'translation_enabled'):
            flag = value.get(key, False)
            if type(flag) is not bool:
                raise ValueError('Domain switch must be a boolean: ' + key)
            result[key] = flag
        strength = value.get('strength', 1.2)
        if type(strength) not in (int, float) or not math.isfinite(strength) or not 0 <= strength <= 2:
            raise ValueError('Domain strength must be between 0 and 2')
        result['strength'] = float(strength)
        profiles = value.get('profiles', result['profiles'])
        if not isinstance(profiles, list) or not 1 <= len(profiles) <= 32:
            raise ValueError('Domain profiles count must be between 1 and 32')
        result['profiles'] = []
        ids = set()
        names = set()
        for profile in profiles:
            if not isinstance(profile, dict):
                raise ValueError('Invalid domain profile entry')
            ident = profile.get('id') or uuid.uuid4().hex
            name = profile.get('name', '')
            if not isinstance(ident, str) or not _ALLOWED_ID.match(ident) or ident in ids:
                raise ValueError('Invalid or duplicate domain profile ID')
            if not isinstance(name, str) or not 1 <= len(name.strip()) <= 80 or name.strip().casefold() in names:
                raise ValueError('Domain profile name is empty, duplicate, or too long')
            background = profile.get('background', '')
            terms = profile.get('terms', [])
            if not isinstance(background, str) or len(background) > 600:
                raise ValueError('Domain background must be at most 600 characters')
            if not isinstance(terms, list) or len(terms) > 64:
                raise ValueError('Each domain profile may contain at most 64 terms')
            clean_terms = []
            seen_terms = set()
            for term in terms:
                if not isinstance(term, str) or not 1 <= len(term.strip()) <= 160 or '\n' in term or '\r' in term:
                    raise ValueError('Domain term must be a single non-empty line of at most 160 characters')
                item = term.strip()
                if item not in seen_terms:
                    clean_terms.append(item)
                    seen_terms.add(item)
            if len(background) + sum(map(len, clean_terms)) > 4096:
                raise ValueError('Domain background and terms exceed maximum length')
            if _has_control_tag(background + '\n' + '\n'.join(clean_terms)):
                raise ValueError('Domain configuration must not contain model control tokens')
            preferred = profile.get('preferred_names', {})
            if not isinstance(preferred, dict) or len(preferred) > 32:
                raise ValueError('Preferred names must group at most 32 target languages')
            preferred_clean = {}
            entry_count = 0
            preferred_size = 0
            for language, mapping in preferred.items():
                if not isinstance(language, str) or not 1 <= len(language.strip()) <= 80 or '\n' in language or '\r' in language:
                    raise ValueError('Invalid preferred-name target language')
                language = language.strip()
                if language.casefold() in {k.casefold() for k in preferred_clean} or not isinstance(mapping, dict):
                    raise ValueError('Duplicate or invalid preferred-name language entry')
                target = {}
                seen_sources = set()
                for source, preferred_name in mapping.items():
                    for item in (source, preferred_name):
                        if not isinstance(item, str) or not 1 <= len(item.strip()) <= 160 or '\n' in item or '\r' in item:
                            raise ValueError('Preferred-name pairs must be single non-empty lines of at most 160 characters')
                        if _has_control_tag(item):
                            raise ValueError('Preferred names must not contain model control tokens')
                    source = source.strip()
                    preferred_name = preferred_name.strip()
                    if source.casefold() in seen_sources:
                        raise ValueError('Duplicate source term in preferred names')
                    seen_sources.add(source.casefold())
                    target[source] = preferred_name
                    entry_count += 1
                    preferred_size += len(source) + len(preferred_name)
                preferred_clean[language] = target
            if entry_count > 256 or preferred_size > 16384:
                raise ValueError('Preferred names exceed size limits')
            result['profiles'].append({
                'id': ident,
                'name': name.strip(),
                'background': background.strip(),
                'terms': clean_terms,
                'preferred_names': preferred_clean,
            })
            ids.add(ident)
            names.add(name.strip().casefold())
        result['active'] = value.get('active', result['profiles'][0]['id'])
        if result['active'] not in ids:
            raise ValueError('Selected domain profile does not exist')
        return result
    except (ValueError, TypeError):
        if strict:
            raise
        return default_domain_bias()


def active_domain(value):
    config = default_domain_bias()
    return config, config['profiles'][0]


def build_context(profile):
    return ''


def model_bias(value, model_id):
    return {'context': '', 'terms': [], 'strength': 0.}


def domain_translation_glossary(value, text, target_language, limit=24, max_chars=1200):
    return []
