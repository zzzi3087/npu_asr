"""Route every user-visible Chinese literal through tr() so language packs can translate it.

A literal is wrapped unless it doubles as an identifier: dictionary keys, subscripts,
comparisons, regular expressions, SQL, ``.get()`` defaults for non-display keys, and any
value that is used in one of those positions anywhere in src/.  f-strings become
``tr('template').format(...)`` so a pack can translate the whole sentence.

Usage: python tools/wrap_ui_strings.py [--report FILE] [--skip] file.py ...
"""
import argparse,ast,io,json,re,sys,tokenize
from pathlib import Path

CJK=re.compile(r'[\u3000-\u303f\u4e00-\u9fff\uff00-\uffef]')
SQL=re.compile(r'\b(SELECT|UPDATE|INSERT|DELETE|WHERE|FROM|JOIN)\b',re.I)
REGEX_CALLS={'compile','match','search','sub','fullmatch','findall','finditer','split','escape'}
ACCESS_CALLS={'get','pop','setdefault'}
DISPLAY_KEYS={'error','title','name','text','message','detail','reason','claim','label','summary','note'}
SKIP_FILES={'domain_bias.py','physical_quantities.py','languages.py','text_rules.py','translation.py',
    'package_smoke.py','command_line.py','i18n.py','subtitle_search.py','final_delivery.py','storage.py',
    'file_batch_translation.py'}
SILENT=tokenize.NL,tokenize.NEWLINE,tokenize.INDENT,tokenize.DEDENT,tokenize.COMMENT
SUBSCRIPT_BEFORE={tokenize.NAME,tokenize.NUMBER,tokenize.STRING}


def decode(text):
    try:return ast.literal_eval(text)
    except (ValueError,SyntaxError):return None


def tokens_of(source):
    return [token for token in tokenize.generate_tokens(io.StringIO(source).readline)
        if token.type not in SILENT]


def scan(path):
    """Every string literal of a module with the context needed to judge it."""
    source=path.read_text('utf-8')
    lines=source.split('\n')
    tokens=tokens_of(source)
    items=[];stack=[];index=0

    def text_between(start,end):
        if start[0]==end[0]:return lines[start[0]-1][start[1]:end[1]]
        parts=[lines[start[0]-1][start[1]:]]+lines[start[0]:end[0]-1]+[lines[end[0]-1][:end[1]]]
        return '\n'.join(parts)

    while index<len(tokens):
        token=tokens[index];previous=tokens[index-1] if index else None
        owner=tokens[index-2] if index>=2 else None
        subscript=(previous is not None and previous.string=='[' and owner is not None
            and owner.type in SUBSCRIPT_BEFORE)
        if token.type==tokenize.FSTRING_START:
            depth=1;cursor=index+1
            while cursor<len(tokens) and depth:
                if tokens[cursor].type==tokenize.FSTRING_START:depth+=1
                elif tokens[cursor].type==tokenize.FSTRING_END:depth-=1
                cursor+=1
            end=tokens[cursor-1].end
            items.append(dict(kind='fstring',start=token.start,end=end,subscript=subscript,
                text=text_between(token.start,end),previous=previous,
                following=tokens[cursor] if cursor<len(tokens) else None,call=stack[-1] if stack else None))
            index=cursor;continue
        if token.type==tokenize.STRING:
            items.append(dict(kind='string',start=token.start,end=token.end,text=token.string,
                previous=previous,subscript=subscript,
                following=tokens[index+1] if index+1<len(tokens) else None,
                call=stack[-1] if stack else None))
            if stack and stack[-1]['args']==0 and stack[-1]['first'] is None:
                stack[-1]['first']=decode(token.string)
        if token.string=='(':
            name=previous.string if previous is not None and previous.type==tokenize.NAME else None
            stack.append({'name':name,'args':0,'first':None})
        elif token.string==')':
            if stack:stack.pop()
        elif token.string==',' and stack:
            stack[-1]['args']+=1
        index+=1
    return items


def identifier_reason(item,value):
    previous=item['previous'];following=item['following'];call=item['call']
    if call is not None and call['name']=='tr':return 'already translated'
    if following is not None and following.string==':':return 'dictionary key or annotation'
    if following is not None and following.type in (tokenize.STRING,tokenize.FSTRING_START):
        return 'implicit concatenation'
    if previous is not None and previous.type in (tokenize.STRING,tokenize.FSTRING_END):
        return 'implicit concatenation'
    if item.get('subscript'):return 'subscript'
    if previous is not None and previous.string in ('==','!=','in','not','is'):return 'comparison'
    if following is not None and following.string in ('==','!=','in','is'):return 'comparison'
    if call is not None and call['name'] in REGEX_CALLS:return 'regular expression'
    if call is not None and call['name'] in ACCESS_CALLS:
        if call['args']==0:return 'mapping key'
        if call['first'] not in DISPLAY_KEYS:return 'mapping default'
    if SQL.search(value or ''):return 'SQL text'
    return None


def dangerous_values(paths):
    """Literal values that identify something rather than describe something."""
    found={}
    for path in paths:
        for item in scan(path):
            value=decode(item['text']) if item['kind']=='string' else None
            if not isinstance(value,str) or not CJK.search(value):continue
            reason=identifier_reason(item,value)
            if reason and reason!='already translated':
                found.setdefault(value,[]).append(f'{path.name}:{item["start"][0]} ({reason})')
    return found


def fstring_template(raw):
    """Split an f-string into a format template plus argument sources."""
    quote=next((char for char in raw if char in '\'"'),None)
    if quote is None or raw.lstrip('fFrRbB').startswith(quote*3):return None
    body=raw[raw.index(quote)+1:raw.rindex(quote)]
    template=[];args=[];index=0
    while index<len(body):
        char=body[index]
        if body.startswith('{{',index):template.append('{{');index+=2;continue
        if body.startswith('}}',index):template.append('}}');index+=2;continue
        if char!='{':template.append(char);index+=1;continue
        depth=0;cursor=index;inner_quote=None
        while cursor<len(body):
            current=body[cursor]
            if inner_quote:
                if current=='\\':cursor+=2;continue
                if current==inner_quote:inner_quote=None
            elif current in '\'"':inner_quote=current
            elif current=='{':depth+=1
            elif current=='}':
                depth-=1
                if depth==0:break
            cursor+=1
        if cursor>=len(body):return None
        inner=body[index+1:cursor]
        if '{' in inner or '}' in inner:return None
        head,colon,spec=inner.partition(':')
        expression,mark,conversion=head.partition('!')
        if conversion or not expression.strip():return None
        args.append(expression.strip())
        template.append('{'+str(len(args)-1)+((':'+spec) if colon and spec else '')+'}')
        index=cursor+1
    text=''.join(template)
    if not CJK.search(text):return None
    if quote in text and ('"' if quote=="'" else "'") in text:return None
    delimiter='"' if quote in text else "'"
    call='tr('+delimiter+text+delimiter+')'
    return call+('.format('+', '.join(args)+')' if args else '')


def process(path,dangerous,report):
    source=path.read_text('utf-8')
    lines=source.split('\n')
    items=scan(path)
    edits=[]
    for item in items:
        if item['kind']=='string':
            value=decode(item['text'])
            if not isinstance(value,str) or not CJK.search(value):continue
            reason=identifier_reason(item,value)
            if reason is None and value in dangerous:
                reason='identifier elsewhere: '+dangerous[value][0]
            if reason is not None:
                report.append({'file':path.name,'line':item['start'][0],'text':value,'reason':reason})
                continue
            edits.append((item['start'],item['end'],'tr('+item['text']+')'))
        else:
            if not CJK.search(item['text']):continue
            reason=identifier_reason(item,item['text'])
            if reason is None:
                replacement=fstring_template(item['text'])
                if replacement is None:reason='f-string needs a manual template'
            if reason is not None:
                report.append({'file':path.name,'line':item['start'][0],'text':item['text'],'reason':reason})
                continue
            edits.append((item['start'],item['end'],replacement))
    if not edits:return False
    for start,end,replacement in sorted(edits,reverse=True):
        if start[0]!=end[0]:
            report.append({'file':path.name,'line':start[0],'text':'','reason':'multi-line literal skipped'})
            continue
        line=lines[start[0]-1]
        lines[start[0]-1]=line[:start[1]]+replacement+line[end[1]:]
    text='\n'.join(lines)
    if 'from i18n import tr' not in text:
        body=text.split('\n')
        future=[i for i,line in enumerate(body) if line.startswith('from __future__')]
        if future:insert=future[-1]+1
        else:insert=next(i for i,line in enumerate(body) if line.startswith(('import ','from ')))
        body.insert(insert,'from i18n import tr')
        text='\n'.join(body)
    raw=path.read_bytes()
    path.write_bytes((text.replace('\n','\r\n') if b'\r\n' in raw else text).encode('utf-8'))
    return True


def main():
    parser=argparse.ArgumentParser()
    parser.add_argument('files',nargs='+')
    parser.add_argument('--report',type=Path)
    parser.add_argument('--skip',action='store_true',help='leave data and prompt modules alone')
    args=parser.parse_args()
    dangerous=dangerous_values(sorted(Path('src').glob('*.py')))
    report=[]
    for path in (Path(name) for name in args.files):
        if args.skip and path.name in SKIP_FILES:continue
        print(path.name,'changed' if process(path,dangerous,report) else 'unchanged')
    if args.report:args.report.write_text(json.dumps(report,ensure_ascii=False,indent=1),'utf-8')
    print('literals left raw:',len(report))
    return 0


if __name__=='__main__':
    sys.exit(main())
