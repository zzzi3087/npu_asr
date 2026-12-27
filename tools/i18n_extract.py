"""Collect every tr() key used by the source tree.

Usage: python tools/i18n_extract.py [--out build/i18n/_keys.json]
Keys are the Chinese literals passed to tr(); ``{0}``-style placeholders belong
to converted f-strings and must survive translation unchanged.  Display strings
that live in data modules (language and model names) are included as well
because the UI wraps them at the point of use.
"""
import argparse,ast,io,json,re,sys,tokenize
from pathlib import Path

CJK=re.compile(r'[\u3000-\u303f\u4e00-\u9fff\uff00-\uffef]')
SILENT=tokenize.NL,tokenize.NEWLINE,tokenize.INDENT,tokenize.DEDENT,tokenize.COMMENT
DATA_MODULES=('languages.py','theme.py','settings_pages.py')


def keys_of(path):
    source=path.read_text('utf-8')
    tokens=[token for token in tokenize.generate_tokens(io.StringIO(source).readline)
        if token.type not in SILENT]
    for index,token in enumerate(tokens):
        if token.type!=tokenize.STRING or index<2:continue
        if tokens[index-1].string!='(' or tokens[index-2].string!='tr':continue
        try:value=ast.literal_eval(token.string)
        except (ValueError,SyntaxError):continue
        if isinstance(value,str) and CJK.search(value):yield value


def data_keys(path):
    """Chinese string constants of module-level data tables."""
    tree=ast.parse(path.read_text('utf-8'))
    for node in tree.body:
        if not isinstance(node,(ast.Assign,ast.AnnAssign,ast.AugAssign)):continue
        for child in ast.walk(node.value):
            if isinstance(child,ast.Constant) and isinstance(child.value,str) and CJK.search(child.value):
                yield child.value


def main():
    parser=argparse.ArgumentParser()
    parser.add_argument('--out',type=Path,default=Path('build/i18n/_keys.json'))
    parser.add_argument('--source',type=Path,default=Path('src'))
    parser.add_argument('--parts',type=int,default=3,help='also write _keys_N.json chunks')
    args=parser.parse_args()
    found=set()
    for path in sorted(args.source.glob('*.py')):
        found.update(keys_of(path))
        if path.name in DATA_MODULES:found.update(data_keys(path))
    ordered=sorted(found)
    args.out.parent.mkdir(parents=True,exist_ok=True)
    args.out.write_text(json.dumps(ordered,ensure_ascii=False,indent=1),'utf-8')
    if args.parts>1:
        size=(len(ordered)+args.parts-1)//args.parts
        for index in range(args.parts):
            chunk=ordered[index*size:(index+1)*size]
            (args.out.parent/f'_keys_{index+1}.json').write_text(
                json.dumps(chunk,ensure_ascii=False,indent=1),'utf-8')
    print(f'{len(ordered)} keys, {sum(len(key) for key in ordered)} characters -> {args.out}')
    return 0


if __name__=='__main__':
    sys.exit(main())
