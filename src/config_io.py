"""Portable, versioned configuration. Never reads or exports Credential Manager."""
from i18n import tr,LANGUAGES as UI_LANGUAGES
import copy,json,math,re,uuid
from pathlib import Path
from urllib.parse import urlsplit,urlunsplit,parse_qsl,urlencode
from storage import default_settings
from theme import DEFAULT_COLORS,normalize_colors,normalize_theme
from typography import normalize_typography
from languages import LANGUAGES,ASR_MODELS,supported_language
from audio_gain import DEFAULT_AGC,normalize_agc
from domain_bias import normalize_domain_bias
from desktop_caption_config import normalize_desktop_captions
from audio_sources import normalize_audio_source

FORMAT='parakeet-npu-settings'
SECRET_NAMES={'apikey','authorization','accesstoken','secret','token','password','credential','credentials','clientsecret','refreshtoken','xapikey','xauthtoken','anthropicapikey'}

def is_secret(key):return re.sub('[^a-z0-9]','',str(key).lower()) in SECRET_NAMES

def without_secrets(value):
    if isinstance(value,dict):return {key:without_secrets(item) for key,item in value.items() if not is_secret(key)}
    if isinstance(value,list):return [without_secrets(item) for item in value]
    return value

def clean_url(value):
    try:p=urlsplit(value)
    except ValueError:raise ValueError(tr('API 地址格式无效')) from None
    if p.username or p.password:raise ValueError(tr('API 地址不能包含用户名或密码'))
    query=urlencode([(key,val) for key,val in parse_qsl(p.query,keep_blank_values=True) if not is_secret(key) and key.lower()!='key'])
    return urlunsplit((p.scheme,p.netloc,p.path,query,p.fragment))

def checked_colors(value):
    if not isinstance(value,dict):raise ValueError(tr('配色配置必须是对象'))
    for key,color in value.items():
        if key in DEFAULT_COLORS and (not isinstance(color,str) or not re.fullmatch(r'#[0-9a-fA-F]{6}',color.strip())):
            raise ValueError(tr('颜色须为 #RRGGBB：')+key)
    return normalize_colors(value)

def validate_configuration(value):
    if not isinstance(value,dict):raise ValueError(tr('配置必须是 JSON 对象'))
    result=default_settings()
    for key in result:
        if key in value:result[key]=copy.deepcopy(value[key])
    for key,lo,hi in [('english_size',12,72),('chinese_size',12,72),('opacity',40,100),('interval',.5,2)]:
        number=result[key]
        if type(number) not in (int,float) or not math.isfinite(number) or not lo<=number<=hi:
            raise ValueError(tr('数值超出范围：')+key)
        if key!='interval':result[key]=int(number)
    for key in ('translate','topmost','quiet','show_source','show_translation','show_timestamp','close_to_tray','minimize_to_tray',
        'progressive_translation','final_delivery_enabled','show_pending_source','file_translate_default',
        'legacy_segmentation','show_uncertain_marks'):
        if type(result[key]) is not bool:raise ValueError(tr('布尔参数无效：')+key)
    if result['interval'] not in (.5,.75,1.,1.5,2.):raise ValueError(tr('预览间隔须为 0.5、0.75、1、1.5 或 2 秒'))
    if result['ui_language'] not in {code for code,_ in UI_LANGUAGES}:raise ValueError(tr('不支持的界面语言'))
    if type(result['progressive_translation_limit']) is not int or not 1<=result['progressive_translation_limit']<=10:
        raise ValueError(tr('每句预译次数须为 1–10 的整数'))
    gap=result['progressive_translation_interval']
    if type(gap) not in (int,float) or not math.isfinite(gap) or not .5<=gap<=5:
        raise ValueError(tr('预译最短间隔须为 0.5–5 秒'))
    wait=result['confirmation_wait']
    if type(wait) not in (int,float) or not math.isfinite(wait) or not .5<=wait<=6:
        raise ValueError(tr('Parakeet 字幕确认等待上限须为 0.5–6 秒'))
    delivery_wait=result['final_delivery_wait']
    if type(delivery_wait) not in (int,float) or not math.isfinite(delivery_wait) or not .5<=delivery_wait<=60:
        raise ValueError(tr('正式字幕最长等待须为 0.5–60 秒'))
    delivery_words=result['final_delivery_words']
    if type(delivery_words) is not int or not 1<=delivery_words<=500:
        raise ValueError(tr('正式字幕待提交词数阈值须为 1–500 的整数'))
    if result['segmentation']=='record':result['segmentation']='sentence'
    if result['segmentation']=='fast':result['segmentation']='balanced'
    if result['segmentation'] not in ('balanced','sentence'):raise ValueError(tr('不支持的分句策略'))
    result['typography']=normalize_typography(result['typography'],strict=True)
    if result['asr_model'] not in {ident for _,ident in ASR_MODELS}:raise ValueError(tr('不支持的转录模型'))
    if result['feature_backend'] not in ('numpy','gpu'):raise ValueError(tr('不支持的音频特征计算设备'))
    if result['source_language'] not in {item[0] for item in LANGUAGES}:raise ValueError(tr('不支持的转录语言'))
    if not supported_language(result['asr_model'],result['source_language']):raise ValueError(tr('所选模型不支持此转录语言'))
    if not isinstance(result['target_language'],str) or not 1<=len(result['target_language'].strip())<=80:raise ValueError(tr('翻译目标语言无效'))
    if not isinstance(result['agc'],dict):raise ValueError(tr('增益参数必须是对象'))
    result['agc']=normalize_agc(result['agc'],strict=True)
    result['domain_bias']=normalize_domain_bias(result['domain_bias'],strict=True)
    result['desktop_captions']=normalize_desktop_captions(result['desktop_captions'],strict=True)
    result['audio_source']=normalize_audio_source(value.get('audio_source'),strict=True,legacy=result.get('microphone_name',''))
    result['colors']=checked_colors(result['colors'])
    result['theme']=normalize_theme(result.get('theme'),strict=True)
    themes=result['saved_themes']
    if not isinstance(themes,list) or len(themes)>100:raise ValueError(tr('自定义配色方案数量无效'))
    result['saved_themes']=[];theme_ids=set();names=set()
    for theme in themes:
        if not isinstance(theme,dict) or not isinstance(theme.get('name'),str) or not 1<=len(theme['name'].strip())<=80:
            raise ValueError(tr('自定义配色名称无效'))
        name=theme['name'].strip()
        if name in names:raise ValueError(tr('存在同名自定义配色'))
        ident=theme.get('id') or uuid.uuid4().hex
        if not isinstance(ident,str) or len(ident)>100 or ident in theme_ids:raise ValueError(tr('自定义配色 ID 无效'))
        result['saved_themes'].append({'id':ident,'name':name,'colors':checked_colors(theme.get('colors',{}))})
        theme_ids.add(ident);names.add(name)
    profiles=result['profiles']
    if not isinstance(profiles,list) or not 1<=len(profiles)<=100:raise ValueError(tr('翻译服务配置数量无效'))
    result['profiles']=[];ids=set()
    for profile in profiles:
        if not isinstance(profile,dict):raise ValueError(tr('翻译服务配置无效'))
        p=without_secrets({key:copy.deepcopy(val) for key,val in profile.items()
            if key in {'id','name','protocol','base_url','model','auth','api_version','workspace','reasoning','extra'}})
        for key,default in [('id',uuid.uuid4().hex),('name',tr('自定义服务')),('protocol','openai'),('base_url',''),
            ('model',''),('auth','auto'),('api_version','2023-06-01'),('workspace',''),('reasoning','auto')]:
            p.setdefault(key,default)
            if not isinstance(p[key],str) or len(p[key])>2048:raise ValueError(tr('翻译服务字段无效：')+key)
        if not p['id'] or p['id'] in ids:raise ValueError(tr('翻译服务 ID 重复或为空'))
        if p['protocol'] not in ('openai','anthropic') or p['auth'] not in ('auto','bearer','x-api-key','api-key','none'):
            raise ValueError(tr('不支持的接口或认证格式'))
        if p['reasoning'] not in ('auto','off','low','medium','high','max'):
            raise ValueError(tr('不支持的思考模式'))
        p['base_url']=clean_url(p['base_url'])
        p.setdefault('extra',{})
        if not isinstance(p['extra'],dict):raise ValueError(tr('服务额外参数必须是对象'))
        if set(p['extra']) & {'model','messages','system','stream','tools','tool_choice'}:
            raise ValueError(tr('额外参数不能覆盖 model、messages、system、stream 或工具字段'))
        result['profiles'].append(p);ids.add(p['id'])
    if result['selected_profile'] not in ids:raise ValueError(tr('所选翻译服务不存在'))
    if not isinstance(result['microphone_name'],str) or len(result['microphone_name'])>1000:raise ValueError(tr('麦克风名称无效'))
    result['version']=3
    result['main_layout_version']=2
    return result

def export_configuration(settings,path):
    clean=validate_configuration(settings)
    document={'format':FORMAT,'version':1,'settings':clean}
    target=Path(path);temp=target.with_name(target.name+'.tmp')
    temp.write_text(json.dumps(document,ensure_ascii=False,indent=2,allow_nan=False),'utf-8')
    temp.replace(target)

def import_configuration(path):
    path=Path(path)
    if path.stat().st_size>2*1024*1024:raise ValueError(tr('配置文件超过 2 MB'))
    try:doc=json.loads(path.read_text('utf-8-sig'))
    except (ValueError,UnicodeError):raise ValueError(tr('无法解析 JSON 配置文件')) from None
    if not isinstance(doc,dict):raise ValueError(tr('配置必须是 JSON 对象'))
    if 'format' in doc:
        if doc['format']!=FORMAT or type(doc.get('version')) is not int or doc.get('version')!=1:raise ValueError(tr('不支持的配置格式或版本'))
        doc=doc.get('settings')
    elif not any(key in doc for key in ('profiles','colors','typography','english_size')):
        raise ValueError(tr('文件中没有可识别的工作台配置'))
    return validate_configuration(doc)
