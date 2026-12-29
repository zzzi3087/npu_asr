"""Speech-aware live gain with bounded amplification, slew and peak protection."""
import math
import numpy as np
from native_audio import LIBRARY,NativeGain,native_quiet_gain

DEFAULT_AGC={'enabled':True,'target_db':-26.,'max_gain_db':36.,'manual_db':0.,'ceiling_db':-1.}
MINIMUM_GAIN=10**(-24/20)


def quiet_gain(audio,maximum=32.,target=.025):
    """One bounded linear gain for VAD; no noise gate or separate model."""
    if not audio.size:return 1.
    if LIBRARY is not None and audio.dtype==np.float32 and audio.flags.c_contiguous and 0<audio.size<=16384:
        return native_quiet_gain(audio,maximum,target)
    flat=np.asarray(audio,dtype=np.float64).reshape(-1)
    if not np.all(np.isfinite(flat)):flat=np.where(np.isfinite(flat),flat,0.)
    rms=float(np.sqrt(np.mean(flat*flat)));peak=float(np.max(np.abs(flat)))
    return 1. if rms<1e-9 else max(1.,min(maximum,target/rms,.9/max(peak,1e-9)))

def normalize_agc(value=None,strict=False):
    result=dict(DEFAULT_AGC)
    if value is None:return result
    if not isinstance(value,dict):
        if strict:raise ValueError('自动增益配置必须是对象')
        return result
    if 'enabled' in value:
        enabled=value.get('enabled')
        if type(enabled) is bool:result['enabled']=enabled
        elif strict:raise ValueError('自动增益 enabled 必须是布尔值')
        else:result['enabled']=bool(enabled)
    for key,lo,hi in [('target_db',-36,-16),('max_gain_db',0,48),('manual_db',-24,24),('ceiling_db',-6,-.2)]:
        if key not in value:continue
        v=value.get(key)
        if type(v) in (int,float) and math.isfinite(v) and lo<=v<=hi:result[key]=float(v)
        elif strict:raise ValueError(f'自动增益参数超出范围：{key}')
    return result


class DynamicGain:
    def __init__(self,settings=None,*,native=True):
        self._native=NativeGain() if native and LIBRARY is not None else None
        self.backend='native' if self._native else 'numpy'
        self.gain=1.;self.input_db=-120.;self.output_db=-120.;self.limited=False
        self._block_size=0;self.configure(settings)
    def configure(self,settings):
        self.settings=normalize_agc(settings)
        p=self.settings
        self.manual=10**(p['manual_db']/20);self.maximum=10**(p['max_gain_db']/20)
        self.target=10**(p['target_db']/20);self.ceiling=10**(p['ceiling_db']/20)
        if self._native:self._native.configure(p['enabled'],self.manual,self.maximum,self.target,self.ceiling)
    def process(self,block,speech=True):
        p=self.settings;block=np.asarray(block,dtype=np.float32)
        size=block.size
        if not size:return block.copy()
        if self._native and block.flags.c_contiguous and size<=16384:
            self._native.state.gain=self.gain
            output=self._native.process(block,speech);state=self._native.state
            self.gain=state.gain;self.input_db=state.input_db;self.output_db=state.output_db;self.limited=bool(state.limited)
            return output
        if size!=self._block_size:
            # Capture uses 512-sample blocks. Rebuild only for a changed size.
            self._block_size=size
            self._ramp=np.linspace(0,1,size,dtype=np.float32) if size>1 else np.ones(1,dtype=np.float32)
            self._envelope=np.empty(size,np.float32)
            self._attack=math.exp(-size/(16000*.025));self._release=math.exp(-size/(16000*.35))
        flat=block.reshape(-1)
        if not np.all(np.isfinite(flat)):flat=np.where(np.isfinite(flat),flat,0.).astype(np.float32)
        flat64=flat.astype(np.float64)
        rms=math.sqrt(float(np.dot(flat64,flat64))/size);peak=float(np.max(np.abs(flat64)))
        self.input_db=20*math.log10(max(rms,1e-6));self.limited=False
        desired=self.manual
        if p['enabled']:
            desired=self.gain
            if speech and rms>1e-8:desired=min(self.maximum,self.target/rms)*self.manual
            desired=max(MINIMUM_GAIN,min(desired,self.maximum))
        ceiling=self.ceiling
        if peak>1e-9:desired=min(desired,ceiling/peak)
        previous=self.gain
        coefficient=self._attack if desired<previous else self._release
        self.gain=desired+(previous-desired)*coefficient
        if peak*self.gain>ceiling:
            self.gain=ceiling/peak;previous=min(previous,self.gain);self.limited=True
        np.multiply(self._ramp,self.gain-previous,out=self._envelope)
        self._envelope+=previous
        output=(flat*self._envelope).reshape(block.shape)
        output_peak=float(np.max(np.abs(output)))
        if output_peak>ceiling:
            output*=ceiling/output_peak;self.limited=True
        out64=output.reshape(-1).astype(np.float64)
        out_rms=math.sqrt(float(np.dot(out64,out64))/size)
        self.output_db=20*math.log10(max(out_rms,1e-6))
        return output
    def metrics(self):
        return {'gain_db':round(20*math.log10(max(self.gain,1e-9)),1),
            'input_dbfs':round(self.input_db,1),'output_dbfs':round(self.output_db,1),'gain_limited':self.limited}
