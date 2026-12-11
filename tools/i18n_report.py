"""Report Chinese literals that are not routed through tr() yet.

Usage: python tools/i18n_report.py [files...]   (defaults to src/*.py)
Lines already inside tr(...) are ignored; data modules can be excluded with
--skip to keep prompts, term lists and language names out of the report.
"""
import argparse,re,sys
from pathlib import Path

CJK=re.compile(r'[\u3000-\u303f\u4e00-\u9fff\uff00-\uffef]')
LITERAL=re.compile(r'''(?<![A-Za-z0-9_])(f|r|rf|fr)?((?:'(?:[^'\\\n]|\\.)*')|(?:"(?:[^"\\\n]|\\.)*"))''')
SKIP={'domain_bias.py','physical_quantities.py','languages.py','text_rules.py','translation.py',
    'package_smoke.py','command_line.py','i18n.py','subtitle_search.py','final_delivery.py'}


def unwrapped(line):
    """Chinese literals on a line that no tr() call already covers."""
    masked=re.sub(r'tr\((?:[^()\n]*)\)','',line)
    return [match.group(0) for match in LITERAL.finditer(masked) if CJK.search(match.group(2))]


def main():
    parser=argparse.ArgumentParser()
    parser.add_argument('files',nargs='*')
    parser.add_argument('--skip',action='store_true',help='skip data/prompt modules')
    args=parser.parse_args()
    paths=[Path(name) for name in args.files] or sorted(Path('src').glob('*.py'))
    total=0
    for path in paths:
        if args.skip and path.name in SKIP:continue
        hits=[(number,line.strip()) for number,line in enumerate(path.read_text('utf-8').split('\n'),1)
            if unwrapped(line)]
        if not hits:continue
        total+=len(hits)
        print(f'== {path.name} ({len(hits)})')
        for number,line in hits:print(f'  {number}: {line[:150]}')
    print(f'total lines with unwrapped Chinese literals: {total}')
    return 0


if __name__=='__main__':
    sys.exit(main())
