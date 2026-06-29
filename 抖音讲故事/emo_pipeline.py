"""
抖音 Emo 语录短视频制作流水线
用法:
  python emo_pipeline.py                              # 处理 scripts/emo/ 下所有 txt
  python emo_pipeline.py scripts/emo/示例_自卑.txt    # 处理单个文件
  python emo_pipeline.py --lang ja scripts/emo/xxx.txt
  python emo_pipeline.py --bgm bgm/other.mp3 scripts/emo/xxx.txt
"""
import os
import sys
import json
import re
import shutil
import time
import subprocess
import hashlib
import hmac
import argparse

from pathlib import Path
import requests
import opencc

# ========== 配置 ==========
GPT_SOVITS_DIR = r"E:\GPT-SoVITS-v2pro-20250604\GPT-SoVITS-v2pro-20250604"
API_URL = "http://127.0.0.1:9880"

# 参考音频（声音克隆）
REF_AUDIO_PATH = r"C:\Users\32130\Desktop\workflow\抖音讲故事\ref\ref_audio.wav"
PROMPT_TEXT = "你你的这个事情，这地下恋啊，搞地下恋，搞地下情人不可取，好吧。"
PROMPT_LANG = "zh"

# 输入输出
EMO_TEXT_DIR = r"C:\Users\32130\Desktop\workflow\抖音讲故事\scripts\emo"
EMO_CURRENT_FILE = "02_备胎.txt"  # 改成你要生成的文案文件名，None 则处理全部
EMO_BG_IMAGE = r"C:\Users\32130\Desktop\workflow\抖音讲故事\picture\emo\emo_bg.png"
EMO_OUTPUT_DIR = r"C:\Users\32130\Desktop\workflow\抖音讲故事\output\emo"
TEMP_DIR = r"C:\Users\32130\Desktop\workflow\抖音讲故事\temp\emo"

# BGM
BGM_ENABLED = True
BGM_FILE = r"C:\Users\32130\Desktop\workflow\抖音讲故事\bgm\here_with_me_tove_ball_loop.mp3"
BGM_VOLUME = 0.25
BGM_OFFSET = 0

# 封面帧
COVER_IMAGE = r"C:\Users\32130\Pictures\孙笑川.jpg"

# TTS参数
VOICE_LANG = "zh"  # "zh" 或 "ja"
TEXT_SPLIT_METHOD = "cut5"
BATCH_SIZE = 1
SPEED_FACTOR = 1.0

# 视频参数
VIDEO_FPS = 30
VOICE_VOLUME = 1.0

# 字幕样式基准（基于 1080x1920 缩放）
SUB_FONT_NAME = "Noto Sans SC"
_SUB_BASE_HEIGHT = 1920
SUB_FONT_SIZE = 190
SUB_MARGIN_V = 80
SUB_SECONDARY_FONT_SIZE = 130
SUB_SECONDARY_MARGIN_V = 10

# 腾讯翻译 API
TENCENT_SECRET_ID = os.environ.get("TENCENT_SECRET_ID", "")
TENCENT_SECRET_KEY = os.environ.get("TENCENT_SECRET_KEY", "")


# ========== 工具函数 ==========

def ensure_dirs():
    os.makedirs(EMO_OUTPUT_DIR, exist_ok=True)
    os.makedirs(TEMP_DIR, exist_ok=True)


def _safe_remove(path):
    """删除文件，遇到 PermissionError 时重试最多 5 次。"""
    for _ in range(5):
        try:
            os.remove(path)
            return
        except PermissionError:
            time.sleep(1)


def _write_concat_file(audio_files, output_path):
    """写入 ffmpeg concat 文件列表，自动处理路径转义。"""
    with open(output_path, "w", encoding="utf-8") as f:
        for af in audio_files:
            safe_path = af.replace("\\", "/").replace("'", "'\\''")
            f.write(f"file '{safe_path}'\n")


def check_api_running():
    """检查GPT-SoVITS API是否已运行"""
    try:
        requests.get(API_URL, timeout=3)
        return True
    except requests.RequestException:
        return False


def start_api_server():
    """启动GPT-SoVITS API服务器"""
    if check_api_running():
        print("[OK] GPT-SoVITS API 已在运行")
        return None

    print("[启动] 正在启动 GPT-SoVITS API 服务器...")
    api_script = os.path.join(GPT_SOVITS_DIR, "api_v2.py")
    config_path = os.path.join(GPT_SOVITS_DIR, "GPT_SoVITS", "configs", "tts_infer.yaml")

    proc = subprocess.Popen(
        [sys.executable, api_script, "-a", "127.0.0.1", "-p", "9880", "-c", config_path],
        cwd=GPT_SOVITS_DIR,
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
    )

    print("[等待] 等待API服务器启动...")
    for i in range(120):
        time.sleep(2)
        if check_api_running():
            print("[OK] API服务器已启动")
            return proc
        if proc.poll() is not None:
            print("[错误] API服务器启动失败")
            sys.exit(1)

    print("[超时] API服务器启动超时")
    sys.exit(1)


def get_media_duration(path):
    """获取音视频时长"""
    result = subprocess.run(
        ["ffprobe", "-v", "quiet", "-print_format", "json", "-show_format", path],
        capture_output=True, text=True, encoding="utf-8", errors="replace"
    )
    info = json.loads(result.stdout)
    return float(info["format"]["duration"])


def get_image_dimensions(path):
    """获取图片宽高，返回 (width, height)，自动对齐到偶数。"""
    result = subprocess.run(
        ["ffprobe", "-v", "quiet", "-select_streams", "v:0",
         "-show_entries", "stream=width,height",
         "-print_format", "json", path],
        capture_output=True, text=True, encoding="utf-8", errors="replace"
    )
    info = json.loads(result.stdout)
    stream = info["streams"][0]
    w = int(stream["width"]) // 2 * 2  # 对齐偶数
    h = int(stream["height"]) // 2 * 2
    return w, h


def _sub_scaled(video_height):
    """根据视频高度缩放字幕参数，返回 (font_size, margin_v, sec_font_size, sec_margin_v, outline)。"""
    scale = video_height / _SUB_BASE_HEIGHT
    return (
        max(20, int(SUB_FONT_SIZE * scale)),
        max(4, int(SUB_MARGIN_V * scale)),
        max(14, int(SUB_SECONDARY_FONT_SIZE * scale)),
        max(2, int(SUB_SECONDARY_MARGIN_V * scale)),
        max(2, int(5 * scale)),
    )


def _strip_subtitle_punct(text):
    """去除字幕文本中的所有标点符号（中日英）"""
    punct = ('。！？，、；…：·""''「」【】《》（）～—…、'
             ',.!?;:()"[]{}')
    text = re.sub('[' + re.escape(punct) + ']', '', text)
    return text.strip()


def split_text(text, max_chars=20):
    """将文本按标点切分成字幕级别短句。
    返回 (chunks, para_flags)，para_flags[i]=True 表示该句是新段落的开头。"""
    paragraphs = re.split(r'\n+', text)
    paragraphs = [p.strip() for p in paragraphs if p.strip()]

    chunks = []
    para_flags = []

    for para in paragraphs:
        parts = re.split(r'(?<=[。！？，、；…,;!?"":])', para)
        parts = [re.sub(r'[。！？，、；…,;!?"":]+$', '', p).strip() for p in parts]
        parts = [p for p in parts if p]

        first_in_para = True
        for p in parts:
            if len(p) <= max_chars:
                chunks.append(p)
                para_flags.append(first_in_para)
                first_in_para = False
            else:
                while len(p) > max_chars:
                    bp = _find_natural_break(p, max_chars)
                    if bp <= 0:
                        bp = max_chars
                    chunk = p[:bp].strip()
                    if not chunk:
                        chunk = p[:max_chars].strip()
                        bp = max_chars
                    chunks.append(chunk)
                    para_flags.append(first_in_para)
                    first_in_para = False
                    p = p[bp:].strip()
                if p:
                    chunks.append(p)
                    para_flags.append(first_in_para)
                    first_in_para = False

    if not chunks:
        return [text], [True]
    return chunks, para_flags


def _find_natural_break(text, max_chars):
    """在 text 的 [1, max_chars] 范围内寻找最佳自然断点"""
    punct_pattern = re.compile(r'[，,、。！？;；：:]')
    best = -1
    for m in punct_pattern.finditer(text[:max_chars]):
        best = m.end()
    if best > 0:
        return best

    break_words = [
        '的', '了', '在', '是', '就', '也', '都', '还', '但', '而', '和',
        '与', '或', '把', '被', '让', '给', '对', '从', '到', '又', '再',
        '才', '却', '因为', '所以', '如果', '虽然', '然后', '但是', '可是',
    ]
    best = -1
    for w in break_words:
        idx = text[:max_chars].rfind(w)
        if idx > 0:
            candidate = idx
            if candidate > best:
                best = candidate
    if best > 0:
        return best

    return max_chars


def generate_voice_chunk(text, output_path):
    """调用GPT-SoVITS API生成单段语音"""
    payload = {
        "text": text,
        "text_lang": VOICE_LANG,
        "ref_audio_path": REF_AUDIO_PATH,
        "prompt_text": PROMPT_TEXT,
        "prompt_lang": PROMPT_LANG,
        "text_split_method": TEXT_SPLIT_METHOD,
        "batch_size": BATCH_SIZE,
        "speed_factor": SPEED_FACTOR,
        "media_type": "wav",
        "streaming_mode": False,
    }

    max_retries = 2
    for attempt in range(max_retries + 1):
        try:
            resp = requests.post(f"{API_URL}/tts", json=payload, timeout=300)
            if resp.status_code == 200:
                with open(output_path, "wb") as f:
                    f.write(resp.content)
                return True
            print(f"  [错误] TTS失败 (尝试 {attempt + 1}/{max_retries + 1}): {resp.text[:200]}")
        except Exception as e:
            print(f"  [错误] TTS异常 (尝试 {attempt + 1}/{max_retries + 1}): {e}")
        if attempt < max_retries:
            print(f"  [重试] 3秒后重试...")
            time.sleep(3)

    return False


def sanitize_japanese(text):
    """清理翻译返回的日文中的垃圾内容"""
    if not text:
        return text
    text = re.sub(r'[「」]([^「」]+)[「」]\s*[\(（]\d+[：:]\d+[\)）]', r'\1', text)
    text = re.sub(r'[\(（]\d+[：:]\d+[\)）]', '', text)
    text = re.sub(r'[《》「」【】]', '', text)
    text = re.sub(r'[\(（][\d：:.\s]+[\)）]', '', text)
    sentences = re.split(r'[。！？!?]', text)
    seen = set()
    unique = []
    for s in sentences:
        s = s.strip()
        if s and s not in seen:
            seen.add(s)
            unique.append(s)
    text = "。".join(unique)
    text = text.strip("。、，, ")
    return text if text else ""


def _tencent_sign(action, payload):
    """腾讯云 TC3-HMAC-SHA256 签名，返回请求头字典。"""
    service = "tmt"
    host = "tmt.tencentcloudapi.com"
    version = "2018-03-21"
    region = "ap-guangzhou"
    ct = "application/json; charset=utf-8"
    timestamp = int(time.time())
    date = time.strftime("%Y-%m-%d", time.gmtime(timestamp))

    def _sha256(s):
        return hashlib.sha256(s.encode("utf-8")).hexdigest()

    def _hmac_sha256(key, msg):
        return hmac.new(key, msg.encode("utf-8"), hashlib.sha256).digest()

    httpRequestMethod = "POST"
    canonicalUri = "/"
    canonicalQueryString = ""
    canonicalHeaders = f"content-type:{ct}\nhost:{host}\nx-tc-action:{action.lower()}\n"
    signedHeaders = "content-type;host;x-tc-action"
    hashedPayload = _sha256(payload)
    canonicalRequest = f"{httpRequestMethod}\n{canonicalUri}\n{canonicalQueryString}\n{canonicalHeaders}\n{signedHeaders}\n{hashedPayload}"

    algorithm = "TC3-HMAC-SHA256"
    credentialScope = f"{date}/{service}/tc3_request"
    hashedCanonicalRequest = _sha256(canonicalRequest)
    stringToSign = f"{algorithm}\n{timestamp}\n{credentialScope}\n{hashedCanonicalRequest}"

    secretDate = _hmac_sha256(("TC3" + TENCENT_SECRET_KEY).encode("utf-8"), date)
    secretService = _hmac_sha256(secretDate, service)
    secretSigning = _hmac_sha256(secretService, "tc3_request")
    signature = hmac.new(secretSigning, stringToSign.encode("utf-8"), hashlib.sha256).hexdigest()

    authorization = f"{algorithm} Credential={TENCENT_SECRET_ID}/{credentialScope}, SignedHeaders={signedHeaders}, Signature={signature}"
    return {
        "Content-Type": ct,
        "Host": host,
        "X-TC-Action": action,
        "X-TC-Version": version,
        "X-TC-Timestamp": str(timestamp),
        "X-TC-Region": region,
        "Authorization": authorization,
    }


def tencent_translate(texts, from_lang="zh", to_lang="jp"):
    """调用腾讯翻译 API 将文本列表翻译成目标语言。"""
    if not texts:
        return []
    if not TENCENT_SECRET_ID or not TENCENT_SECRET_KEY:
        print("[翻译] 腾讯翻译 API 未配置，跳过翻译")
        return [""] * len(texts)

    # 腾讯 API 语言码映射
    lang_map = {"zh": "zh", "jp": "ja", "ja": "ja", "en": "en"}
    src = lang_map.get(from_lang, from_lang)
    tgt = lang_map.get(to_lang, to_lang)

    all_translated = []
    batch_size = 20

    for start in range(0, len(texts), batch_size):
        batch = texts[start:start + batch_size]
        payload = json.dumps({
            "SourceTextList": batch,
            "Source": src,
            "Target": tgt,
            "ProjectId": 0,
        })
        headers = _tencent_sign("TextTranslateBatch", payload)

        for attempt in range(3):
            try:
                resp = requests.post("https://tmt.tencentcloudapi.com", data=payload.encode("utf-8"), headers=headers, timeout=10)
                data = resp.json()
                resp_data = data.get("Response", {})
                if "TargetTextList" in resp_data:
                    results = [sanitize_japanese(t.strip()) for t in resp_data["TargetTextList"]]
                    all_translated.extend(results)
                    break
                else:
                    err = resp_data.get("Error", {}).get("Message", "未知错误")
                    print(f"[翻译] 腾讯API返回错误: {err}")
                    if attempt < 2:
                        time.sleep(2)
                        headers = _tencent_sign("TextTranslateBatch", payload)
            except Exception as e:
                print(f"[翻译] 请求异常 (尝试 {attempt+1}/3): {e}")
                if attempt < 2:
                    time.sleep(2)
                    headers = _tencent_sign("TextTranslateBatch", payload)
        else:
            print(f"[翻译] 3次重试均失败，保留原文")
            all_translated.extend(batch)

    return all_translated


def translate_subtitles(subtitle_lines):
    """批量翻译字幕行"""
    unique_lines = list(set(subtitle_lines))
    print(f"[翻译] 正在翻译 {len(unique_lines)} 条唯一字幕...")
    translated = tencent_translate(unique_lines, from_lang="zh", to_lang="jp")
    mapping = dict(zip(unique_lines, translated))
    print(f"[翻译] 翻译完成")
    return [mapping.get(line, "") for line in subtitle_lines]


# ========== 核心流程 ==========

def generate_voice_for_emo(text):
    """将 emo 文本转为语音，返回 (voice_path, segments)"""
    chunks, para_flags = split_text(text)
    print(f"[文案] 共分为 {len(chunks)} 条字幕")

    tts_chunks = chunks
    if VOICE_LANG == "ja":
        print("[翻译] 将文案翻译为日文...")
        tts_chunks = tencent_translate(chunks, from_lang="zh", to_lang="jp")
        print(f"[翻译] 完成")

    SILENCE_DUR = 1.0
    silence_path = os.path.join(TEMP_DIR, "silence_1s.wav")

    audio_files = []
    para_silence_flags = []
    segments = []
    current_time = 0.0
    silence_generated = False

    for i, (chunk, tts_text, is_new_para) in enumerate(zip(chunks, tts_chunks, para_flags)):
        if is_new_para and i > 0:
            audio_files.append(silence_path)
            para_silence_flags.append(True)
            current_time += SILENCE_DUR

        out_path = os.path.join(TEMP_DIR, f"voice_{i:03d}.wav")
        print(f"  [{i+1}/{len(chunks)}] 生成中... ({len(tts_text)}字)")
        success = generate_voice_chunk(tts_text, out_path)
        if success:
            if not silence_generated:
                probe = subprocess.run(
                    ["ffprobe", "-v", "quiet", "-print_format", "json", "-show_streams", out_path],
                    capture_output=True, text=True, encoding="utf-8", errors="replace"
                )
                info = json.loads(probe.stdout)
                sr = info["streams"][0].get("sample_rate", "32000")
                ch = info["streams"][0].get("channels", 1)
                cl = "mono" if ch == 1 else "stereo"
                subprocess.run([
                    "ffmpeg", "-y", "-f", "lavfi", "-i", f"anullsrc=r={sr}:cl={cl}",
                    "-t", "1", "-c:a", "pcm_s16le", silence_path
                ], capture_output=True, encoding="utf-8", errors="replace")
                silence_generated = True
            audio_files.append(out_path)
            para_silence_flags.append(False)
            dur = get_media_duration(out_path)
            segments.append({
                "index": i,
                "text": chunk,
                "ja_text": tts_text,
                "audio_path": out_path,
                "duration": round(dur, 3),
                "start_time": round(current_time, 3),
                "end_time": round(current_time + dur, 3),
                "is_para_start": is_new_para,
            })
            current_time += dur
            print(f"    -> {dur:.1f}秒")
        else:
            print(f"    -> 失败，跳过")

    if not audio_files:
        print("[错误] 没有成功生成任何语音")
        return None, []

    # 拼接所有语音
    concat_list = os.path.join(TEMP_DIR, "voice_concat.txt")
    _write_concat_file(audio_files, concat_list)

    voice_output = os.path.join(TEMP_DIR, "voice_full.wav")
    subprocess.run([
        "ffmpeg", "-y", "-f", "concat", "-safe", "0",
        "-i", concat_list, "-c", "copy", voice_output
    ], capture_output=True, encoding="utf-8", errors="replace")

    total_dur = get_media_duration(voice_output)
    print(f"[完成] 语音总时长: {total_dur:.1f}秒")

    return voice_output, segments


def generate_emo_subtitles(segments, video_width, video_height):
    """根据 segments 生成中日双语 ASS 字幕，尺寸适配视频分辨率"""
    ass_path = os.path.join(TEMP_DIR, "subtitles.ass")

    converter = opencc.OpenCC("t2s")

    zh_raw = [converter.convert(seg["text"].strip()) for seg in segments]
    if VOICE_LANG == "ja":
        ja_raw = [seg.get("ja_text", "") for seg in segments]
    else:
        ja_raw = translate_subtitles(zh_raw)
    zh_lines = [_strip_subtitle_punct(zh) for zh in zh_raw]
    ja_lines = [_strip_subtitle_punct(ja) for ja in ja_raw]

    subtitle_events = []
    for seg, zh, ja in zip(segments, zh_lines, ja_lines):
        subtitle_events.append((seg["start_time"], seg["end_time"], zh, ja))

    font_size, margin_v, sec_font_size, sec_margin_v, outline = _sub_scaled(video_height)

    ass_header = f"""[Script Info]
ScriptType: v4.00+
PlayResX: {video_width}
PlayResY: {video_height}

[V4+ Styles]
Format: Name, Fontname, Fontsize, PrimaryColour, SecondaryColour, OutlineColour, BackColour, Bold, Italic, Underline, StrikeOut, ScaleX, ScaleY, Spacing, Angle, BorderStyle, Outline, Shadow, Alignment, MarginL, MarginR, MarginV, Encoding
Style: Default,{SUB_FONT_NAME},{font_size},&H00FFFFFF,&H000000FF,&H00000000,&H80000000,1,0,0,0,100,100,0,0,1,{outline},1,2,50,50,{margin_v},1

[Events]
Format: Layer, Start, End, Style, Name, MarginL, MarginR, MarginV, Effect, Text
"""

    events = []
    for start, end, zh_text, ja_text in subtitle_events:
        sh, sm, ss = int(start // 3600), int((start % 3600) // 60), start % 60
        eh, em, es = int(end // 3600), int((end % 3600) // 60), end % 60
        start_str = f"{sh}:{sm:02d}:{ss:05.2f}"
        end_str = f"{eh}:{em:02d}:{es:05.2f}"
        if ja_text:
            if VOICE_LANG == "ja":
                dialogue_text = f"{zh_text}\\N{{\\mv{sec_margin_v}\\fs{sec_font_size}}}{ja_text}"
            else:
                dialogue_text = f"{ja_text}\\N{{\\mv{sec_margin_v}\\fs{sec_font_size}}}{zh_text}"
        else:
            dialogue_text = zh_text
        events.append(f"Dialogue: 0,{start_str},{end_str},Default,,0,0,0,,{dialogue_text}")

    with open(ass_path, "w", encoding="utf-8-sig") as f:
        f.write(ass_header)
        f.write("\n".join(events))
        f.write("\n")

    print(f"[字幕] 生成 {len(subtitle_events)} 条双语字幕")
    return ass_path


def _emo_insert_cover_frame(current_video, output_path, vw, vh, safe_dir):
    """在 emo 视频开头插入 0.1 秒黑白封面帧，返回新的视频路径。"""
    print("[合成] 正在插入封面帧...")

    # 获取音频参数
    probe_result = subprocess.run(
        ["ffprobe", "-v", "error", "-select_streams", "a:0",
         "-show_entries", "stream=sample_rate,channels", "-of", "csv=p=0", current_video],
        capture_output=True, text=True, encoding="utf-8", errors="replace"
    )
    audio_params = probe_result.stdout.strip().split(",")
    sample_rate = audio_params[0] if audio_params[0] else "44100"
    channels = audio_params[1] if len(audio_params) > 1 else "2"
    channel_layout = "mono" if channels == "1" else "stereo"

    # 缩放封面帧 + 黑白滤镜
    cover_frame = os.path.join(TEMP_DIR, "cover_frame.png")
    subprocess.run([
        "ffmpeg", "-y", "-i", COVER_IMAGE,
        "-vf", f"scale={vw}:{vh}:force_original_aspect_ratio=decrease,"
               f"pad={vw}:{vh}:(ow-iw)/2:(oh-ih)/2:black,"
               f"eq=saturation=0",
        "-frames:v", "1", cover_frame
    ], capture_output=True, text=True, encoding="utf-8", errors="replace", cwd=safe_dir)

    # 生成封面视频片段
    cover_clip = output_path.replace(".mp4", "_cover.mp4")
    subprocess.run([
        "ffmpeg", "-y", "-loop", "1", "-i", cover_frame,
        "-f", "lavfi", "-i", f"anullsrc=r={sample_rate}:cl={channel_layout}",
        "-t", "0.1", "-c:v", "libx264", "-pix_fmt", "yuv420p", "-r", str(VIDEO_FPS),
        "-c:a", "aac", "-b:a", "128k", "-shortest", cover_clip
    ], capture_output=True, text=True, encoding="utf-8", errors="replace", cwd=safe_dir)

    # 拼接封面帧 + 主视频
    concat_list = os.path.join(TEMP_DIR, "cover_concat.txt")
    _write_concat_file([cover_clip, current_video], concat_list)

    concat_out = output_path.replace(".mp4", "_with_cover.mp4")
    concat_result = subprocess.run([
        "ffmpeg", "-y", "-f", "concat", "-safe", "0",
        "-i", concat_list, "-c:v", "libx264", "-preset", "medium", "-crf", "23",
        "-c:a", "aac", "-b:a", "192k", concat_out
    ], capture_output=True, text=True, encoding="utf-8", errors="replace", cwd=safe_dir)

    if concat_result.returncode == 0:
        _safe_remove(current_video)
        print("[合成] 封面帧插入完成")
        return concat_out
    else:
        print(f"[警告] 封面帧插入失败:\n{concat_result.stderr[-300:]}")
        return current_video


def make_emo_video(voice_path, bg_image, bgm_path, output_path, subtitle_path=None, bgm_enabled=False):
    """合成 emo 视频：静态背景图 + 人声 + 字幕，可选 BGM"""
    voice_dur = get_media_duration(voice_path)
    vw, vh = get_image_dimensions(bg_image)
    print(f"[合成] 图片分辨率: {vw}x{vh}")

    base_path = output_path.replace(".mp4", "_base.mp4")

    # 输入：背景图 + 配音 + (可选)BGM
    inputs = ["ffmpeg", "-y",
              "-loop", "1", "-i", bg_image,
              "-i", voice_path]
    input_idx = 2
    if bgm_enabled:
        inputs += ["-i", bgm_path]

    filters = []

    # 背景图直接使用原始尺寸，循环到配音时长
    filters.append(
        f"[0:v]scale={vw}:{vh}:force_original_aspect_ratio=decrease,"
        f"pad={vw}:{vh}:(ow-iw)/2:(oh-ih)/2:black,"
        f"setsar=1,trim=duration={voice_dur},setpts=PTS-STARTPTS[bg]"
    )

    # 音频
    filters.append(f"[1:a]volume={VOICE_VOLUME}[voice]")
    if bgm_enabled:
        filters.append(f"[{input_idx}:a]aloop=loop=-1:size=2147483647,atrim=duration={voice_dur},volume={BGM_VOLUME}[bgm]")
        filters.append(f"[voice][bgm]amix=inputs=2:duration=first:dropout_transition=2[audio_out]")
    else:
        filters.append(f"[voice]acopy[audio_out]")

    # 字幕烧录
    current_video_label = "[bg]"
    if subtitle_path:
        filters.append(f"{current_video_label}ass=sub.ass[subbed]")
        final_video_label = "[subbed]"
    else:
        final_video_label = current_video_label

    filter_complex = ";".join(filters) + f";{final_video_label}[audio_out]concat=n=1:v=1:a=1[outv][outa]"

    cmd = inputs + [
        "-filter_complex", filter_complex,
        "-map", "[outv]", "-map", "[outa]",
        "-c:v", "libx264", "-preset", "medium", "-crf", "23",
        "-c:a", "aac", "-b:a", "192k",
        "-r", str(VIDEO_FPS), "-pix_fmt", "yuv420p",
        "-shortest",
        base_path
    ]

    print("[合成] 正在合成 emo 视频...")
    # 把字幕复制到无中文路径，避免 ffmpeg CWD 含中文导致找不到文件
    safe_dir = os.path.join(os.environ.get("TEMP", "C:\\temp"), "emo_ffmpeg")
    os.makedirs(safe_dir, exist_ok=True)
    safe_ass = os.path.join(safe_dir, "sub.ass").replace("\\", "/")
    if subtitle_path:
        shutil.copy2(subtitle_path, safe_ass)
    result = subprocess.run(cmd, capture_output=True, text=True, encoding="utf-8", errors="replace", cwd=safe_dir)
    if result.returncode != 0:
        print(f"[警告] 合成失败，尝试简化模式:\n{result.stderr[-300:]}")
        fallback_inputs = [
            "ffmpeg", "-y",
            "-loop", "1", "-i", bg_image,
            "-i", voice_path,
        ]
        if bgm_enabled:
            fallback_inputs += ["-i", bgm_path]
        fallback_filters = (
            f"[0:v]scale={vw}:{vh}:force_original_aspect_ratio=decrease,"
            f"pad={vw}:{vh}:(ow-iw)/2:(oh-ih)/2:black,"
            f"setsar=1,trim=duration={voice_dur},setpts=PTS-STARTPTS[bg];"
            f"[1:a]volume={VOICE_VOLUME}[voice]"
        )
        if bgm_enabled:
            fallback_filters += (
                f";[2:a]aloop=loop=-1:size=2147483647,atrim=duration={voice_dur},volume={BGM_VOLUME}[bgm]"
                f";[voice][bgm]amix=inputs=2:duration=first:dropout_transition=2[audio_out]"
            )
        else:
            fallback_filters += ";[voice]acopy[audio_out]"
        if subtitle_path:
            fallback_filters += ";[bg]ass=sub.ass[subbed]"
            fallback_video = "[subbed]"
        else:
            fallback_video = "[bg]"
        fallback_filters += f";{fallback_video}[audio_out]concat=n=1:v=1:a=1[outv][outa]"
        fallback_cmd = fallback_inputs + [
            "-filter_complex", fallback_filters,
            "-map", "[outv]", "-map", "[outa]",
            "-c:v", "libx264", "-preset", "medium", "-crf", "23",
            "-c:a", "aac", "-b:a", "192k",
            "-r", str(VIDEO_FPS), "-pix_fmt", "yuv420p",
            base_path
        ]
        r = subprocess.run(fallback_cmd, capture_output=True, text=True, encoding="utf-8", errors="replace", cwd=safe_dir)
        if r.returncode != 0:
            print(f"[错误] 基础合成也失败:\n{r.stderr[-500:]}")
            return None

    current_video = base_path

    # 插入封面帧
    if COVER_IMAGE and os.path.exists(COVER_IMAGE):
        current_video = _emo_insert_cover_frame(current_video, output_path, vw, vh, safe_dir)

    # 最终输出
    if current_video != output_path:
        for retry in range(5):
            try:
                shutil.copy2(current_video, output_path)
                _safe_remove(current_video)
                break
            except PermissionError:
                time.sleep(2)

    # 清理中间文件
    for suffix in ["_base.mp4", "_cover.mp4", "_with_cover.mp4"]:
        tmp = output_path.replace(".mp4", suffix)
        if os.path.exists(tmp):
            _safe_remove(tmp)

    final_dur = get_media_duration(output_path)
    size_mb = os.path.getsize(output_path) / 1024 / 1024
    print(f"[完成] 输出: {output_path}")
    print(f"[完成] 时长: {final_dur:.1f}秒, 大小: {size_mb:.1f}MB")
    return output_path


# ========== 单文件处理 ==========

def process_single_file(text_file, bgm_file=None, bgm_enabled=False):
    """处理单个 emo 语录文件，生成视频"""
    bgm = bgm_file or BGM_FILE

    print("=" * 50)
    print(f"处理: {os.path.basename(text_file)}")
    print("=" * 50)

    # 读取文案
    with open(text_file, "r", encoding="utf-8") as f:
        text = f.read().strip()
    if not text:
        print("[跳过] 文件为空")
        return None

    print(f"[文案] {text[:50]}...")

    # Step 1: 生成语音
    voice_path, segments = generate_voice_for_emo(text)
    if not voice_path:
        print("[错误] 语音生成失败")
        return None

    # Step 2: 读取图片尺寸，生成字幕
    vw, vh = get_image_dimensions(EMO_BG_IMAGE)
    subtitle_path = generate_emo_subtitles(segments, vw, vh)

    # Step 3: 合成视频
    timestamp = time.strftime("%Y%m%d_%H%M%S")
    date_folder = os.path.join(EMO_OUTPUT_DIR, time.strftime("%Y%m%d"))
    os.makedirs(date_folder, exist_ok=True)
    output_path = os.path.join(date_folder, f"emo_{timestamp}.mp4")

    result = make_emo_video(voice_path, EMO_BG_IMAGE, bgm, output_path, subtitle_path, bgm_enabled=bgm_enabled)
    return result


# ========== 主流程 ==========

def main():
    parser = argparse.ArgumentParser(
        description="抖音 Emo 语录短视频 - 制作流水线",
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog="""使用示例:
  python emo_pipeline.py                              处理 scripts/emo/ 下所有 txt
  python emo_pipeline.py scripts/emo/示例_自卑.txt    处理单个文件
  python emo_pipeline.py --lang ja scripts/emo/xxx.txt  日语配音
  python emo_pipeline.py --enable-bgm                  开启背景音乐
  python emo_pipeline.py --enable-bgm --bgm bgm/other.mp3  指定 BGM 文件
""")
    parser.add_argument("input", nargs="?", default=None,
                        help="单个 txt 文件路径，或目录路径（默认 scripts/emo/）")
    parser.add_argument("--lang", choices=["zh", "ja"], default=None,
                        help="配音语言（zh=中文, ja=日文）")
    parser.add_argument("--enable-bgm", action="store_true", default=False,
                        help="强制开启背景音乐")
    parser.add_argument("--disable-bgm", action="store_true", default=False,
                        help="强制关闭背景音乐")
    parser.add_argument("--bgm", default=None,
                        help="BGM 文件路径")

    args = parser.parse_args()

    # 覆盖语言配置
    global VOICE_LANG
    if args.lang:
        VOICE_LANG = args.lang

    ensure_dirs()

    # 检查外部依赖
    for tool in ["ffmpeg", "ffprobe"]:
        if shutil.which(tool) is None:
            print(f"[缺少] {tool} 未找到，请安装 ffmpeg 并确保其在 PATH 中")
            sys.exit(1)

    # 检查必要文件
    if not os.path.exists(EMO_BG_IMAGE):
        print(f"[缺少] emo 背景图: {EMO_BG_IMAGE}")
        print("[提示] 请放一张 emo 风格的竖屏图片到 picture/emo/emo_bg.png")
        sys.exit(1)
    print(f"[OK] 背景图: {EMO_BG_IMAGE}")

    bgm_enabled = BGM_ENABLED
    if args.enable_bgm:
        bgm_enabled = True
    elif args.disable_bgm:
        bgm_enabled = False
    bgm_file = args.bgm or BGM_FILE
    if bgm_enabled:
        if not os.path.exists(bgm_file):
            print(f"[缺少] BGM 文件: {bgm_file}")
            sys.exit(1)
        print(f"[OK] BGM: {bgm_file}")
    else:
        print("[BGM] 已关闭（加 --enable-bgm 开启）")

    # 启动 API
    api_proc = start_api_server()

    try:
        # 确定要处理的文件列表
        if EMO_CURRENT_FILE is not None:
            txt_files = [os.path.join(EMO_TEXT_DIR, EMO_CURRENT_FILE)]
        elif args.input is not None:
            if os.path.isdir(args.input):
                txt_files = sorted([
                    os.path.join(args.input, f)
                    for f in os.listdir(args.input)
                    if f.endswith(".txt")
                ])
            elif os.path.isfile(args.input):
                txt_files = [args.input]
            else:
                print(f"[错误] 路径不存在: {args.input}")
                sys.exit(1)
        else:
            txt_files = sorted([
                os.path.join(EMO_TEXT_DIR, f)
                for f in os.listdir(EMO_TEXT_DIR)
                if f.endswith(".txt")
            ])

        if not txt_files:
            print(f"[错误] 没有找到 txt 文件")
            sys.exit(1)

        print(f"\n[计划] 共 {len(txt_files)} 个文件待处理")
        for f in txt_files:
            print(f"  - {os.path.basename(f)}")

        # 逐个处理
        results = []
        for txt_file in txt_files:
            result = process_single_file(txt_file, bgm_file, bgm_enabled=bgm_enabled)
            if result:
                results.append(result)

        # 汇总
        print("\n" + "=" * 50)
        print(f"完成! 成功生成 {len(results)}/{len(txt_files)} 个视频")
        for r in results:
            print(f"  - {r}")
        print("=" * 50)

    finally:
        if api_proc:
            print("[提示] API服务器保持运行，手动关闭即可")


if __name__ == "__main__":
    main()
