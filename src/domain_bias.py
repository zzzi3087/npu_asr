"""Compatibility layer for public builds; no built-in glossary data ships here."""
def default_domain_bias():
    return {'active':'general','translation_enabled':False,'parakeet':False,'parakeet_v3':False,
        'qwen':False,'mega':False,'strength':1.2,'profiles':[
            {'id':'general','name':'General','background':'','terms':[],'preferred_names':{}}]}

def normalize_domain_bias(value=None,strict=False):
    return default_domain_bias()

def active_domain(value):
    config=default_domain_bias();return config,config['profiles'][0]

def build_context(profile):
    return ''

def model_bias(value,model_id):
    return {'context':'','terms':[],'strength':0.}

def domain_translation_glossary(value,text,target_language,limit=24,max_chars=1200):
    return []
