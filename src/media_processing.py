"""Bounded, cancellable local-only FFmpeg analysis and PCM preparation."""
from i18n import tr
import json
import math
import os
from pathlib import Path
import queue
import re
import shutil
import subprocess
import tempfile
import threading
import time
from app_paths import RESOURCE_DIR


class FileCancelled(Exception):
    pass


def check_cancel(cancel):
    if cancel.is_set():raise FileCancelled(tr('文件任务已取消；已保存的字幕仍在历史中'))


def media_tools():
    candidates=[RESOURCE_DIR/'media-tools'/'bin']
    if os.environ.get('PARAKEET_FFMPEG_DIR'):candidates.insert(0,Path(os.environ['PARAKEET_FFMPEG_DIR']))
    names=('ffmpeg.exe','ffprobe.exe') if os.name=='nt' else ('ffmpeg','ffprobe')
    for folder in candidates:
        ffmpeg,ffprobe=folder/names[0],folder/names[1]
        if ffmpeg.is_file() and ffprobe.is_file():return str(ffmpeg),str(ffprobe)
    ffmpeg,ffprobe=shutil.which('ffmpeg'),shutil.which('ffprobe')
    if ffmpeg and ffprobe:return ffmpeg,ffprobe
    raise RuntimeError(tr('缺少 FFmpeg/ffprobe，请使用完整安装包；源码运行可安装 FFmpeg 并加入 PATH'))


def process_options():
    return {'creationflags':subprocess.CREATE_NO_WINDOW|subprocess.BELOW_NORMAL_PRIORITY_CLASS} if os.name=='nt' else {}


def _safe_int(value, default=0):
    try:
        return int(value)
    except (ValueError, TypeError):
        return default


def _input_arg(path):
    raw = str(path)
    if os.name != 'nt' and (raw.startswith('-') or ':' in Path(raw).name):
        return str(Path(raw).resolve())
    return raw


def _stop(process):
    try:
        if process.poll() is None:
            try:
                process.terminate()
                process.wait(timeout=1)
            except subprocess.TimeoutExpired:
                process.kill()
                try:process.wait(timeout=5)
                except (subprocess.TimeoutExpired, OSError):pass
            except OSError:
                pass
    finally:
        for pipe in (process.stdout, process.stderr):
            if pipe is not None:
                try:pipe.close()
                except OSError:pass


def probe(path,cancel):
    _,ffprobe=media_tools();check_cancel(cancel)
    command=[ffprobe,'-v','error','-protocol_whitelist','file,pipe','-select_streams','a:0',
        '-show_entries','format=duration,size,format_name:stream=index,codec_name,sample_rate,channels,channel_layout,duration',
        '-of','json',_input_arg(path)]
    process=subprocess.Popen(command,stdout=subprocess.PIPE,stderr=subprocess.PIPE,stdin=subprocess.DEVNULL,**process_options())
    deadline=time.monotonic()+60
    try:
        while True:
            check_cancel(cancel)
            try:out,error=process.communicate(timeout=.2);break
            except subprocess.TimeoutExpired:
                if time.monotonic()>deadline:raise RuntimeError(tr('读取媒体信息超时，请检查文件或磁盘'))
        if process.returncode:raise RuntimeError(tr('无法读取音频文件，文件可能损坏或格式不受支持'))
        try:info=json.loads(out)
        except (ValueError,TypeError):raise RuntimeError(tr('无法读取音频文件，文件可能损坏或格式不受支持')) from None
        if not isinstance(info,dict) or not info.get('streams'):raise ValueError(tr('该文件没有可转录的音轨'))
        stream=info['streams'][0];fmt=info.get('format') or {}
        duration=finite(stream.get('duration')) or finite(fmt.get('duration')) or 0.
        return {'duration':max(0.,duration),'sample_rate':_safe_int(stream.get('sample_rate',0)),
            'channels':_safe_int(stream.get('channels',0)),'codec':str(stream.get('codec_name') or 'unknown'),
            'format':str(fmt.get('format_name') or 'unknown'),'size':path.stat().st_size}
    finally:_stop(process)


def finite(value):
    try:number=float(value)
    except (ValueError,TypeError):return None
    return number if math.isfinite(number) else None


_STANDARD_WAV_PCM = {'pcm_s16le','pcm_s24le','pcm_s32le','pcm_f32le','pcm_u8'}


def run_ffmpeg(command,cancel,duration,progress):
    """Drain stdout/stderr separately; bounded memory/disk and stall watchdog."""
    lines=queue.Queue(maxsize=128)
    process=subprocess.Popen(command,stdout=subprocess.PIPE,stderr=subprocess.PIPE,stdin=subprocess.DEVNULL,**process_options())
    def read():
        try:
            for raw in iter(process.stdout.readline,b''):
                try:lines.put_nowait(raw.decode('utf-8','replace').strip())
                except queue.Full:pass
        finally:
            try:process.stdout.close()
            except OSError:pass
    tail_chunks=[]
    tail_bytes=[0]
    important_lines=[]
    in_json=[False]
    json_buf=[]
    def read_err():
        try:
            for raw in iter(process.stderr.readline,b''):
                text=raw.decode('utf-8','replace')
                if '[astats@' in text:
                    important_lines.append(text)
                    if len(important_lines)>256:del important_lines[:-256]
                if in_json[0] or '"input_i"' in text or (text.lstrip().startswith('{') and not in_json[0]):
                    if text.lstrip().startswith('{') and not in_json[0]:
                        json_buf.clear();in_json[0]=True
                    if in_json[0]:
                        json_buf.append(text)
                        if '}' in text:
                            in_json[0]=False
                            important_lines.append(''.join(json_buf))
                            if len(important_lines)>256:del important_lines[:-256]
                            json_buf.clear()
                        elif sum(len(x) for x in json_buf)>16384:
                            in_json[0]=False;json_buf.clear()
                tail_chunks.append(text);tail_bytes[0]+=len(text)
                while tail_bytes[0]>131072 and len(tail_chunks)>1:
                    removed=tail_chunks.pop(0);tail_bytes[0]-=len(removed)
        finally:
            try:process.stderr.close()
            except OSError:pass
    reader=threading.Thread(target=read,daemon=True);reader.start()
    err_reader=threading.Thread(target=read_err,daemon=True);err_reader.start()
    last=0.;seconds=0.;last_activity=time.monotonic()
    stall_timeout=180.
    try:
        while process.poll() is None or reader.is_alive() or not lines.empty():
            check_cancel(cancel)
            try:line=lines.get(timeout=.15)
            except queue.Empty:
                if time.monotonic()-last_activity>stall_timeout:
                    raise RuntimeError(tr('FFmpeg 处理超时，请检查文件或磁盘'))
                continue
            last_activity=time.monotonic()
            if line.startswith('out_time_us='):
                try:seconds=max(seconds,int(line.partition('=')[2])/1e6)
                except ValueError:continue
                now=time.monotonic()
                if now-last>=.2:
                    progress(min(.999,seconds/duration) if duration else None,seconds);last=now
        process.wait();err_reader.join(timeout=2);check_cancel(cancel)
        text=''.join(tail_chunks)+'\n'+''.join(important_lines)
        if process.returncode:
            # Do not put input paths or FFmpeg's unbounded diagnostics in UI/logs.
            raise RuntimeError(tr('FFmpeg 无法解码或预处理该文件，请检查格式、可用磁盘空间和文件完整性'))
        progress(1.,seconds)
        return text
    finally:
        _stop(process);reader.join(timeout=2);err_reader.join(timeout=2)


def filters(options):
    channel=options.get('selected_channel')
    return ([f'pan=mono|c0=c{int(channel)}'] if channel is not None else [])+[
        'aformat=sample_fmts=flt:channel_layouts=mono']+(['highpass=f=80'] if options.get('highpass') else [])


def analyze(path,info,options,cancel,progress):
    ffmpeg,_=media_tools()
    channel_guard=info['channels']>1 and options.get('selected_channel') is None
    chain=(['astats@source=metadata=0:reset=0:measure_perchannel=RMS_level:measure_overall=none'] if channel_guard else [])
    chain+=filters(options)+['astats@mono=metadata=0:reset=0:measure_perchannel=none:measure_overall=RMS_level+Peak_level+DC_offset',
        'loudnorm=I=-20:TP=-2:LRA=11:print_format=json']
    command=[ffmpeg,'-hide_banner','-nostdin','-nostats','-threads','1','-filter_threads','1','-stats_period','0.25',
        '-progress','pipe:1','-protocol_whitelist','file,pipe','-i',_input_arg(path),'-map','0:a:0','-vn','-sn','-dn',
        '-af',','.join(chain),'-f','null','-']
    span=.5 if channel_guard else 1.
    text=run_ffmpeg(command,cancel,info['duration'],lambda fraction,seconds:progress(None if fraction is None else fraction*span,seconds))
    matches=re.findall(r'\{\s*"input_i".*?\}',text,re.S)
    if not matches:raise RuntimeError(tr('FFmpeg 未返回响度测量结果'))
    try:stats=json.loads(matches[-1])
    except (ValueError,TypeError):raise RuntimeError(tr('FFmpeg 未返回响度测量结果')) from None
    def measurement(label):
        found=re.findall(r'\[astats@mono @[^\]]+\] '+re.escape(label)+r':\s*([-+\w.]+)',text)
        return finite(found[-1]) if found else None
    result=dict(info,lufs=finite(stats.get('input_i')),true_peak=finite(stats.get('input_tp')),
        loudness_range=finite(stats.get('input_lra')),rms_db=measurement('RMS level dB'),
        sample_peak=measurement('Peak level dB'),dc_offset=measurement('DC offset'))
    if channel_guard:
        levels=[finite(v) for v in re.findall(r'\[astats@source @[^\]]+\] RMS level dB:\s*([-+\w.]+)',text)]
        candidates=[(level,index) for index,level in enumerate(levels) if level is not None]
        if candidates:
            strongest,index=max(candidates)
            if strongest>-65 and (result['rms_db'] is None or result['rms_db']<strongest-15):
                # Opposite-polarity channels can erase speech in a simple downmix.
                selected=analyze(path,info,dict(options,selected_channel=index),cancel,
                    lambda fraction,seconds:progress(None if fraction is None else .5+.5*fraction,seconds))
                selected['warnings'].insert(0,tr('混合声道出现明显抵消，已改用第 {0} 个声道以保留语音').format(index+1))
                return selected
        progress(1.,info['duration'])
    warnings=[];gain=0.;speech_enhancement=False
    reference=result['lufs'] if result['lufs'] is not None else result['rms_db']
    peak=result['true_peak'] if result['true_peak'] is not None else result['sample_peak']
    if reference is None or reference<-85:
        warnings.append(tr('音频接近静音，未放大底噪；可能没有可识别的语音'))
    elif options.get('normalize',True):
        target=-20. if result['lufs'] is not None else -26.
        wanted=target-reference
        speech_enhancement = reference < -35. and peak is not None and wanted > -2.-peak+8.
        if speech_enhancement:
            warnings.append(tr('低音量且夹杂高峰值，已启用轻度降噪、动态增益与峰值保护，目标约 −16 LUFS；不能恢复原有失真'))
        elif abs(wanted)>=2. or (peak is not None and peak>-1.):
            gain=min(24.,wanted,-2.-peak) if peak is not None else min(24.,wanted)
            if wanted>24. and gain>=24.:warnings.append(tr('已限制最大增益为 24 dB；极低音量仍可能影响识别'))
    if peak is not None and peak>=-.1:warnings.append(tr('原音频可能已有削波失真，音量调整不能修复已损失的信息'))
    if abs(result['dc_offset'] or 0)>0.02:warnings.append(tr('检测到明显直流偏置，可尝试开启 80 Hz 低频过滤'))
    result.update(gain_db=round(gain,2),speech_enhancement=speech_enhancement,
        warnings=warnings,highpass=bool(options.get('highpass')),
        selected_channel=options.get('selected_channel'))
    return result


def prepare(path,directory,stats,cancel,progress):
    # Reuse compatible PCM without another encode; never modify the input file.
    if stats['codec'] in _STANDARD_WAV_PCM and stats['sample_rate']==16000 and stats['channels']==1 and not stats['highpass'] and not stats.get('speech_enhancement') and abs(stats['gain_db'])<.01 and path.suffix.lower() in ('.wav','.wave'):
        progress(1.,stats['duration']);return path
    free=shutil.disk_usage(directory).free
    if stats['duration'] and free<stats['duration']*64000+64*1024*1024:
        raise RuntimeError(tr('临时磁盘空间不足，16 kHz 单声道缓存每小时约需 230 MB'))
    ffmpeg,_=media_tools();target=directory/'prepared.wav'
    chain=filters(stats)
    if stats.get('speech_enhancement'):
        if not stats['highpass']:chain.append('highpass=f=80')
        chain+=['afftdn=nr=6:nf=-65','dynaudnorm=f=250:g=31:p=0.9:m=100:r=0.12:s=5',
            'loudnorm=I=-16:TP=-2:LRA=11','aresample=16000',
            'alimiter=limit=0.794328:level=false:latency=true']
    elif abs(stats['gain_db'])>=.01:chain.append(f'volume={stats["gain_db"]:.2f}dB')
    command=[ffmpeg,'-hide_banner','-nostdin','-nostats','-threads','1','-filter_threads','1','-stats_period','0.25',
        '-progress','pipe:1','-protocol_whitelist','file,pipe','-i',_input_arg(path),'-map','0:a:0','-vn','-sn','-dn',
        '-af',','.join(chain),'-ac','1','-ar','16000','-c:a','pcm_f32le','-rf64','auto','-y',str(target)]
    run_ffmpeg(command,cancel,stats['duration'],progress)
    return target
