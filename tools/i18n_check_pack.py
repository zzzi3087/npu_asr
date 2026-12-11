"""Merge and validate a language pack against the extracted source keys.

Usage: python tools/i18n_check_pack.py <code> [--merge]
``--merge`` rebuilds resources/lang/<code>.json from build/i18n/parts/<code>-*.json
plus build/i18n/delta/<code>.json, then checks keys, placeholders and line breaks.
"""
import argparse,json,re,sys
from pathlib import Path

PLACEHOLDER=re.compile(r'\{[^{}]*\}')


def main():
    parser=argparse.ArgumentParser()
    parser.add_argument('code')
    parser.add_argument('--merge',action='store_true')
    args=parser.parse_args()
    workspace=Path('build/i18n')
    keys=json.loads((workspace/'_keys.json').read_text('utf-8'))
    pack_path=Path('resources/lang')/f'{args.code}.json'
    if args.merge:
        merged={}
        for part in sorted((workspace/'parts').glob(f'{args.code}-*.json')):
            merged.update(json.loads(part.read_text('utf-8')))
        delta=workspace/'delta'/f'{args.code}.json'
        if delta.is_file():merged.update(json.loads(delta.read_text('utf-8')))
        # Keys the source no longer routes through tr() must not linger in a pack.
        merged={key:value for key,value in merged.items() if key in set(keys)}
        pack_path.parent.mkdir(parents=True,exist_ok=True)
        pack_path.write_text(json.dumps(merged,ensure_ascii=False,indent=1),'utf-8')
    try:
        pack=json.loads(pack_path.read_text('utf-8-sig'))
    except (OSError,ValueError) as error:
        print(f'{pack_path}: unreadable ({error})')
        return 1
    problems=[]
    for key in keys:
        value=pack.get(key)
        if not isinstance(value,str) or not value.strip():
            problems.append(f'missing or empty: {key[:60]!r}')
            continue
        if sorted(PLACEHOLDER.findall(key))!=sorted(PLACEHOLDER.findall(value)):
            problems.append(f'placeholders changed: {key[:60]!r} -> {value[:60]!r}')
        if value.count('\n')!=key.count('\n'):
            problems.append(f'line breaks changed: {key[:60]!r}')
    known=set(keys)
    for key in pack:
        if key not in known:problems.append(f'unknown key: {key[:60]!r}')
    print(f'{args.code}: {len(pack)} entries, {len(problems)} problems')
    for line in problems[:25]:print('  '+line)
    return 1 if problems else 0


if __name__=='__main__':
    sys.exit(main())
