"""
抖音AI声音克隆短视频制作流水线
用法: python pipeline.py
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
import datetime as _dt
import requests
from pathlib import Path
import opencc

# ========== 配置 ==========
GPT_SOVITS_DIR = r"E:\GPT-SoVITS-v2pro-20250604\GPT-SoVITS-v2pro-20250604"
API_URL = "http://127.0.0.1:9880"

# 参考音频（孙笑川）
REF_AUDIO_PATH = r"C:\Users\32130\Desktop\workflow\抖音讲故事\ref\ref_audio.wav"
PROMPT_TEXT = "你你的这个事情，这地下恋啊，搞地下恋，搞地下情人不可取，好吧。"
PROMPT_LANG = "zh"

# 输入
STORY_FILE = r"C:\Users\32130\Desktop\workflow\抖音讲故事\scripts\story\火锅店.txt"
GAME_VIDEO = r"C:\Users\32130\Desktop\workflow\抖音讲故事\gameplay\空洞骑士\巫区.mp4"
GAME_VIDEO_2 = r"C:\Users\32130\Desktop\workflow\抖音讲故事\gameplay\空洞骑士\机械师.mp4"  # 不够时拼接第二个视频
BGM_FILE = r"C:\Users\32130\Desktop\workflow\抖音讲故事\bgm\rifle.flac"
CHARACTER_IMAGE = r"C:\Users\32130\Desktop\workflow\抖音讲故事\ref\character_cutout.png"
CHARACTER_WIDTH = 450  # 角色图片缩放宽度（像素）

# 封面帧（视频第一帧，发布时作为抖音封面，每天自动轮换）
COVER_DIR = r"C:\Users\32130\Desktop\workflow\抖音讲故事\picture\story"
COVER_COUNT = 17  # 图片总数
COVER_START_DATE = _dt.date(2026, 5, 18)  # 从这天起第1张，之后每天+1轮换


def _get_today_cover():
    days_since = (_dt.date.today() - COVER_START_DATE).days
    today_index = (days_since % COVER_COUNT) + 1
    return os.path.join(COVER_DIR, f"{today_index}.jpg")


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


# 输出目录
OUTPUT_DIR = r"C:\Users\32130\Desktop\workflow\抖音讲故事\output\story"
TEMP_DIR = r"C:\Users\32130\Desktop\workflow\抖音讲故事\temp\story"

# TTS参数
VOICE_LANG = "zh"  # 语音语言："zh"=中文  "ja"=日文
TEXT_SPLIT_METHOD = "cut5"
BATCH_SIZE = 1
SPEED_FACTOR = 1.0

# 视频参数
BGM_VOLUME = 0.25  # BGM音量（相对于人声）
VOICE_VOLUME = 1.0  # 人声音量
BGM_OFFSET = 0  # BGM从第几秒开始播放（跳过前奏）

# 字幕样式
SUB_FONT_NAME = "Noto Sans SC"
SUB_FONT_SIZE = 115  # 主字幕字号
SUB_MARGIN_V = 8  # 主字幕距底部距离
SUB_SECONDARY_FONT_SIZE = 78  # 副字幕字号
SUB_SECONDARY_MARGIN_V = 2  # 副字幕距主字幕距离

# 腾讯翻译 API（用于中日双语字幕）
TENCENT_SECRET_ID = os.environ.get("TENCENT_SECRET_ID", "")
TENCENT_SECRET_KEY = os.environ.get("TENCENT_SECRET_KEY", "")


# ========== 工具函数 ==========

def ensure_dirs():
    os.makedirs(OUTPUT_DIR, exist_ok=True)
    os.makedirs(TEMP_DIR, exist_ok=True)


def check_api_running():
    """检查GPT-SoVITS API是否已运行"""
    try:
        resp = requests.get(API_URL, timeout=3)
        # Any response (even 4xx/5xx) means the server is listening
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

    # 等待API启动
    print("[等待] 等待API服务器启动...")
    for i in range(120):  # 最多等2分钟
        time.sleep(2)
        if check_api_running():
            print("[OK] API服务器已启动")
            return proc
        if proc.poll() is not None:
            print("[错误] API服务器启动失败")
            sys.exit(1)

    print("[超时] API服务器启动超时")
    sys.exit(1)


def _strip_subtitle_punct(text):
    """去除字幕文本中的所有标点符号（中日英）及引号括号等。"""
    punct = ('。！？，、；…：·“”‘’'  # 中日文标点+中文引号
             '「」【】《》（）～—…、'                       # 中日文符号
             ',.!?;:()"[]{}')                             # 英文标点
    text = re.sub('[' + re.escape(punct) + ']', '', text)
    return text.strip()


def _find_natural_break(text, max_chars):
    """在 text 的 [1, max_chars] 范围内寻找最佳自然断点，返回切分位置。
    优先级：标点 > 语气词/助词前 > 介词前 > 强制切 max_chars。"""
    # 1. 在范围内找最靠右的标点
    punct_pattern = re.compile(r'[，,、。！？;；：:]')
    best = -1
    for m in punct_pattern.finditer(text[:max_chars]):
        best = m.end()
    if best > 0:
        return best

    # 2. 在范围内找最靠右的助词/语气词/介词（在其前面断开）
    break_words = [
        '的', '了', '在', '是', '就', '也', '都', '还', '但', '而', '和',
        '与', '或', '把', '被', '让', '给', '对', '从', '到', '又', '再',
        '才', '却', '因为', '所以', '如果', '虽然', '然后', '但是', '可是',
        '于是', '而且', '以及', '或者', '并且', '因此', '不过', '只是',
        '没有', '不是', '这个', '那个', '一个', '这样', '那样',
    ]
    best = -1
    for w in break_words:
        # 尽量在这些词前面断开（断点 = 词的起始位置）
        idx = text[:max_chars].rfind(w)
        if idx > 0:  # 不断在最开头
            candidate = idx
            if candidate > best:
                best = candidate
    if best > 0:
        return best

    # 3. 强制切 max_chars
    return max_chars


def split_text(text, max_chars=20):
    """将文本按标点切分成字幕级别短句。
    返回 (chunks, para_flags)，para_flags[i]=True 表示该句是新段落的开头。"""
    # 先按换行分段落
    paragraphs = re.split(r'\n+', text)
    paragraphs = [p.strip() for p in paragraphs if p.strip()]

    chunks = []
    para_flags = []

    for para in paragraphs:
        # 每个段落内按标点切分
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
                        # fallback: 强制切 max_chars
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


def generate_all_voice(text):
    """将完整文本转为语音，返回(voice_path, segments)。
    每条字幕独立生成TTS，用真实音频时长作为字幕时间。
    段落之间插入1秒静音停顿。
    日语模式下先翻译再生成TTS。"""
    chunks, para_flags = split_text(text)
    print(f"[文案] 共分为 {len(chunks)} 条字幕")

    # 日语模式：先批量翻译
    tts_chunks = chunks
    if VOICE_LANG == "ja":
        print("[翻译] 将文案翻译为日文...")
        tts_chunks = tencent_translate(chunks, from_lang="zh", to_lang="jp")
        print(f"[翻译] 完成")

    SILENCE_DUR = 1.0
    silence_path = os.path.join(TEMP_DIR, "silence_1s.wav")

    audio_files = []
    segments = []
    current_time = 0.0
    silence_generated = False

    for i, (chunk, tts_text, is_new_para) in enumerate(zip(chunks, tts_chunks, para_flags)):
        # 段落开头插入静音（第一句不需要）
        if is_new_para and i > 0:
            audio_files.append(silence_path)
            current_time += SILENCE_DUR

        out_path = os.path.join(TEMP_DIR, f"voice_{i:03d}.wav")
        print(f"  [{i+1}/{len(chunks)}] 生成中... ({len(tts_text)}字)")
        success = generate_voice_chunk(tts_text, out_path)
        if success:
            # 用第一段语音的格式生成静音文件（确保采样率/声道一致）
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
        sys.exit(1)

    # 拼接所有语音（含段落间静音）
    concat_list = os.path.join(TEMP_DIR, "voice_concat.txt")
    _write_concat_file(audio_files, concat_list)

    voice_output = os.path.join(TEMP_DIR, "voice_full.wav")
    subprocess.run([
        "ffmpeg", "-y", "-f", "concat", "-safe", "0",
        "-i", concat_list, "-c", "copy", voice_output
    ], capture_output=True, encoding="utf-8", errors="replace")

    total_dur = get_media_duration(voice_output)
    print(f"[完成] 语音总时长: {total_dur:.1f}秒")

    return voice_output, segments, para_flags, silence_path


def get_media_duration(path):
    """获取音视频时长"""
    result = subprocess.run(
        ["ffprobe", "-v", "quiet", "-print_format", "json", "-show_format", path],
        capture_output=True, text=True, encoding="utf-8", errors="replace"
    )
    info = json.loads(result.stdout)
    return float(info["format"]["duration"])


def sanitize_japanese(text):
    """清理翻译返回的日文中的垃圾内容（时间戳、重复、括号等）"""
    if not text:
        return text
    # 去除带时间戳的重复片段，如「...」(01：34)...(02：34)
    text = re.sub(r'[「」]([^「」]+)[「」]\s*[\(（]\d+[：:]\d+[\)）]', r'\1', text)
    # 去除孤立的时间戳 (XX:XX)
    text = re.sub(r'[\(（]\d+[：:]\d+[\)）]', '', text)
    # 去除中文书名号和多余引号
    text = re.sub(r'[《》「」【】]', '', text)
    # 去除中英文括号内内容（如果是纯数字/时间）
    text = re.sub(r'[\(（][\d：:.\s]+[\)）]', '', text)
    # 去除重复的日文句子
    sentences = re.split(r'[。！？!?]', text)
    seen = set()
    unique = []
    for s in sentences:
        s = s.strip()
        if s and s not in seen:
            seen.add(s)
            unique.append(s)
    text = "。".join(unique)
    # 去掉尾部多余标点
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
                        headers = _tencent_sign("TextTranslateBatch", payload)  # 重新签名（时间戳更新）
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
    """批量翻译字幕行，返回对应的日文列表。"""
    unique_lines = list(set(subtitle_lines))
    print(f"[翻译] 正在翻译 {len(unique_lines)} 条唯一字幕...")
    translated = tencent_translate(unique_lines, from_lang="zh", to_lang="jp")
    mapping = dict(zip(unique_lines, translated))
    print(f"[翻译] 翻译完成")
    return [mapping.get(line, "") for line in subtitle_lines]


def generate_subtitles_from_segments(segments):
    """根据已有的segments直接生成中日双语 ASS 字幕。
    每个segment就是一条字幕，时间已经是真实音频时长，无需估算。
    ASS 内建完整样式，无需额外 force_style。"""

    ass_path = os.path.join(TEMP_DIR, "subtitles.ass")

    # 繁体转简体
    converter = opencc.OpenCC("t2s")

    # 翻译所有字幕行，然后去除标点
    zh_raw = [converter.convert(seg["text"].strip()) for seg in segments]
    if VOICE_LANG == "ja":
        ja_raw = [seg.get("ja_text", "") for seg in segments]
    else:
        ja_raw = translate_subtitles(zh_raw)
    zh_lines = [_strip_subtitle_punct(zh) for zh in zh_raw]
    ja_lines = [_strip_subtitle_punct(ja) for ja in ja_raw]

    # 构建字幕事件（每条字幕用真实时长）
    subtitle_events = []
    for seg, zh, ja in zip(segments, zh_lines, ja_lines):
        subtitle_events.append((seg["start_time"], seg["end_time"], zh, ja))

    # === 生成 ASS 文件 ===
    # 主字幕 FontSize=65（默认），副字幕用 {\fs78} 缩小到约 58%
    ass_header = f"""[Script Info]
ScriptType: v4.00+
PlayResX: 1920
PlayResY: 1080

[V4+ Styles]
Format: Name, Fontname, Fontsize, PrimaryColour, SecondaryColour, OutlineColour, BackColour, Bold, Italic, Underline, StrikeOut, ScaleX, ScaleY, Spacing, Angle, BorderStyle, Outline, Shadow, Alignment, MarginL, MarginR, MarginV, Encoding
Style: Default,{SUB_FONT_NAME},{SUB_FONT_SIZE},&H00FFFFFF,&H000000FF,&H00000000,&H80000000,1,0,0,0,100,100,0,0,1,3,1,2,50,50,{SUB_MARGIN_V},1

[Events]
Format: Layer, Start, End, Style, Name, MarginL, MarginR, MarginV, Effect, Text
"""

    events = []
    for start, end, zh_text, ja_text in subtitle_events:
        sh, sm, ss = int(start // 3600), int((start % 3600) // 60), start % 60
        eh, em, es = int(end // 3600), int((end % 3600) // 60), end % 60
        start_str = f"{sh}:{sm:02d}:{ss:05.2f}"
        end_str = f"{eh}:{em:02d}:{es:05.2f}"
        # 中文语音：日文在上（小字），中文在下（大字）
        # 日文语音：中文在上（大字），日文在下（小字）
        if ja_text:
            if VOICE_LANG == "ja":
                dialogue_text = f"{zh_text}\\N{{\\mv{SUB_SECONDARY_MARGIN_V}\\fs{SUB_SECONDARY_FONT_SIZE}}}{ja_text}"
            else:
                dialogue_text = f"{ja_text}\\N{{\\mv{SUB_SECONDARY_MARGIN_V}\\fs{SUB_SECONDARY_FONT_SIZE}}}{zh_text}"
        else:
            dialogue_text = zh_text
        events.append(f"Dialogue: 0,{start_str},{end_str},Default,,0,0,0,,{dialogue_text}")

    with open(ass_path, "w", encoding="utf-8-sig") as f:
        f.write(ass_header)
        f.write("\n".join(events))
        f.write("\n")

    print(f"[字幕] 生成 {len(subtitle_events)} 条双语字幕（来自 {len(segments)} 个语音分段）")
    return ass_path


# ========== 分段编辑功能 ==========

def save_segments_json(story_file, voice_lang, segments, para_flags, silence_path, output_path):
    """将分段元数据保存到 JSON 文件。"""
    data = {
        "story_file": story_file,
        "voice_lang": voice_lang,
        "silence_path": silence_path,
        "para_flags": para_flags,
        "segments": segments,
    }
    with open(output_path, "w", encoding="utf-8") as f:
        json.dump(data, f, ensure_ascii=False, indent=2)
    print(f"[保存] 分段元数据: {output_path}")


def load_segments_json(json_path):
    """从 JSON 文件加载分段元数据。"""
    with open(json_path, "r", encoding="utf-8") as f:
        return json.load(f)


def recalculate_segment_times(segments):
    """根据各段的 duration 重新计算 start_time 和 end_time。
    段落间静音（para_flags）的 1 秒停顿也需要考虑。"""
    current_time = 0.0
    for seg in segments:
        # 如果是段落开头且不是第一句，加上 1 秒静音
        if seg.get("is_para_start") and seg["index"] > 0:
            current_time += 1.0
        seg["start_time"] = round(current_time, 3)
        seg["end_time"] = round(current_time + seg["duration"], 3)
        current_time += seg["duration"]
    return segments


def cmd_list(json_path):
    """列出所有分段信息。"""
    data = load_segments_json(json_path)
    segments = data["segments"]
    voice_lang = data.get("voice_lang", "ja")
    print(f"文案: {data.get('story_file', '未知')}")
    print(f"语音语言: {voice_lang}")
    print(f"分段数量: {len(segments)}")
    print("-" * 60)
    total_dur = 0.0
    for seg in segments:
        dur = seg.get("duration", 0)
        total_dur += dur
        status = "✓" if os.path.exists(seg.get("audio_path", "")) else "✗"
        text = seg["text"]
        ja = seg.get("ja_text", "")
        if voice_lang == "ja" and ja:
            print(f"[{seg['index']:3d}] {text}  ({dur:.1f}s) {status}")
            print(f"      -> {ja}")
        else:
            print(f"[{seg['index']:3d}] {text}  ({dur:.1f}s) {status}")
    print("-" * 60)
    print(f"总时长: {total_dur:.1f}秒")


def cmd_regen(json_path, seg_index, custom_text=None):
    """重新生成指定分段的 TTS 语音。"""
    data = load_segments_json(json_path)
    segments = data["segments"]
    voice_lang = data.get("voice_lang", "ja")

    # 找到目标分段
    target = None
    for seg in segments:
        if seg["index"] == seg_index:
            target = seg
            break
    if target is None:
        print(f"[错误] 未找到分段 #{seg_index}")
        sys.exit(1)

    # 确定 TTS 文本
    if custom_text is not None:
        # 用户提供了自定义中文文本，需要翻译
        tts_text = custom_text
        if voice_lang == "ja":
            print(f"[翻译] 翻译自定义文本...")
            translated = tencent_translate([custom_text], from_lang="zh", to_lang="jp")
            tts_text = translated[0] if translated else custom_text
        target["text"] = custom_text
        target["ja_text"] = tts_text if voice_lang == "ja" else target.get("ja_text", "")
    else:
        # 使用原文重新生成
        if voice_lang == "ja":
            tts_text = target.get("ja_text", target["text"])
        else:
            tts_text = target["text"]

    # 生成语音
    audio_path = target["audio_path"]
    print(f"[重新生成] 分段 #{seg_index}: {target['text']}")
    print(f"  TTS文本: {tts_text}")
    success = generate_voice_chunk(tts_text, audio_path)
    if not success:
        print(f"[错误] TTS 生成失败")
        sys.exit(1)

    # 更新时长
    new_dur = get_media_duration(audio_path)
    old_dur = target.get("duration", 0)
    target["duration"] = round(new_dur, 3)
    print(f"  时长: {old_dur:.1f}s -> {new_dur:.1f}s")

    # 重新计算时间轴
    recalculate_segment_times(segments)

    # 保存更新后的 JSON
    with open(json_path, "w", encoding="utf-8") as f:
        json.dump(data, f, ensure_ascii=False, indent=2)
    print(f"[保存] 已更新 {json_path}")


def cmd_rebuild(json_path):
    """从 segments.json 重建视频（跳过 TTS，只重新拼接和编码）。"""
    data = load_segments_json(json_path)
    segments = data["segments"]
    para_flags = data.get("para_flags", [])
    silence_path = data.get("silence_path", os.path.join(TEMP_DIR, "silence_1s.wav"))
    voice_lang = data.get("voice_lang", "ja")

    # 检查所有音频文件是否存在
    missing = [seg for seg in segments if not os.path.exists(seg["audio_path"])]
    if missing:
        print(f"[错误] 缺少 {len(missing)} 个音频文件:")
        for seg in missing[:5]:
            print(f"  #{seg['index']}: {seg['audio_path']}")
        sys.exit(1)

    # 确保静音文件存在
    if not os.path.exists(silence_path):
        print("[生成] 创建静音文件...")
        subprocess.run([
            "ffmpeg", "-y", "-f", "lavfi", "-i", "anullsrc=r=44100:cl=stereo",
            "-t", "1", "-c:a", "pcm_s16le", silence_path
        ], capture_output=True, encoding="utf-8", errors="replace")

    # 重新计算时间轴（确保 start_time/end_time 正确）
    recalculate_segment_times(segments)

    # 拼接所有语音（含段落间静音）
    print(f"[拼接] 合并 {len(segments)} 段语音...")
    audio_files = []
    for seg in segments:
        idx = seg["index"]
        # 段落开头插入静音（第一句不需要）
        if idx < len(para_flags) and para_flags[idx] and idx > 0:
            audio_files.append(silence_path)
        audio_files.append(seg["audio_path"])

    concat_list = os.path.join(TEMP_DIR, "voice_concat.txt")
    _write_concat_file(audio_files, concat_list)

    voice_output = os.path.join(TEMP_DIR, "voice_full.wav")
    subprocess.run([
        "ffmpeg", "-y", "-f", "concat", "-safe", "0",
        "-i", concat_list, "-c", "copy", voice_output
    ], capture_output=True, encoding="utf-8", errors="replace")

    total_dur = get_media_duration(voice_output)
    print(f"[完成] 语音总时长: {total_dur:.1f}秒")

    # 生成字幕
    subtitle_path = generate_subtitles_from_segments(segments)

    # 输出路径：与 JSON 同目录
    json_dir = os.path.dirname(os.path.abspath(json_path))
    timestamp = time.strftime("%Y%m%d_%H%M%S")
    output_path = os.path.join(json_dir, f"video_{timestamp}.mp4")

    # 合成视频
    make_final_video(voice_output, GAME_VIDEO, BGM_FILE, output_path, subtitle_path, GAME_VIDEO_2)
    print(f"\n[完成] 重建视频: {output_path}")


def _insert_cover_frame(current_video, output_path, cover_image):
    """在视频开头插入 0.1 秒封面帧，返回新的视频路径。"""
    print("[合成] 正在插入封面帧...")
    cwd = os.path.dirname(os.path.abspath(__file__))

    # 获取主视频的音频参数
    probe_result = subprocess.run(
        ["ffprobe", "-v", "error", "-select_streams", "a:0",
         "-show_entries", "stream=sample_rate,channels", "-of", "csv=p=0", current_video],
        capture_output=True, text=True, encoding="utf-8", errors="replace"
    )
    audio_params = probe_result.stdout.strip().split(",")
    sample_rate = audio_params[0] if audio_params[0] else "44100"
    channels = audio_params[1] if len(audio_params) > 1 else "2"
    channel_layout = "mono" if channels == "1" else "stereo"

    # 缩放封面帧到 1920x1080
    cover_frame = os.path.join(TEMP_DIR, "cover_frame.png")
    subprocess.run([
        "ffmpeg", "-y", "-i", cover_image,
        "-vf", "scale=1920:1080:force_original_aspect_ratio=decrease,pad=1920:1080:(ow-iw)/2:(oh-ih)/2:white",
        "-frames:v", "1", cover_frame
    ], capture_output=True, text=True, encoding="utf-8", errors="replace", cwd=cwd)

    # 生成封面视频片段
    cover_clip = output_path.replace(".mp4", "_cover.mp4")
    subprocess.run([
        "ffmpeg", "-y", "-loop", "1", "-i", cover_frame,
        "-f", "lavfi", "-i", f"anullsrc=r={sample_rate}:cl={channel_layout}",
        "-t", "0.1", "-c:v", "libx264", "-pix_fmt", "yuv420p", "-r", "30",
        "-c:a", "aac", "-b:a", "128k", "-shortest", cover_clip
    ], capture_output=True, text=True, encoding="utf-8", errors="replace", cwd=cwd)

    # 拼接封面帧 + 主视频
    concat_list = os.path.join(TEMP_DIR, "cover_concat.txt")
    _write_concat_file([cover_clip, current_video], concat_list)

    concat_out = output_path.replace(".mp4", "_with_cover.mp4")
    concat_result = subprocess.run([
        "ffmpeg", "-y", "-f", "concat", "-safe", "0",
        "-i", concat_list, "-c:v", "libx264", "-preset", "medium", "-crf", "23",
        "-c:a", "aac", "-b:a", "192k", concat_out
    ], capture_output=True, text=True, encoding="utf-8", errors="replace", cwd=cwd)

    if concat_result.returncode == 0:
        _safe_remove(current_video)
        print("[合成] 封面帧插入完成")
        return concat_out
    else:
        print(f"[警告] 封面帧插入失败，使用无封面版本:\n{concat_result.stderr[-300:]}")
        return current_video


def make_final_video(voice_path, game_video, bgm_path, output_path, subtitle_path=None, game_video_2=None):
    """合成最终视频：静音游戏画面 + 人声 + BGM + 角色叠加 + 字幕"""
    voice_dur = get_media_duration(voice_path)
    video_dur = get_media_duration(game_video)

    # 如果语音比第一个视频长，拼接第二个视频
    actual_game_video = game_video
    if game_video_2 and os.path.exists(game_video_2) and video_dur < voice_dur:
        video_dur_2 = get_media_duration(game_video_2)
        total_dur = video_dur + video_dur_2
        print(f"[合成] 语音: {voice_dur:.1f}秒, 视频1: {video_dur:.1f}秒, 视频2: {video_dur_2:.1f}秒, 合计: {total_dur:.1f}秒")
        # 用 concat filter 拼接两个视频（去掉音频）
        concat_video = output_path.replace(".mp4", "_concat_video.mp4")
        concat_cmd = [
            "ffmpeg", "-y",
            "-i", game_video,
            "-i", game_video_2,
            "-filter_complex", "[0:v][1:v]concat=n=2:v=1:a=0[outv]",
            "-map", "[outv]",
            "-c:v", "libx264", "-preset", "fast", "-crf", "23",
            "-an",
            concat_video
        ]
        r = subprocess.run(concat_cmd, capture_output=True, text=True, encoding="utf-8", errors="replace")
        if r.returncode == 0:
            actual_game_video = concat_video
            video_dur = total_dur
            print("[合成] 视频拼接完成")
        else:
            print(f"[警告] 视频拼接失败，只用第一个视频:\n{r.stderr[-300:]}")
    else:
        print(f"[合成] 语音: {voice_dur:.1f}秒, 视频: {video_dur:.1f}秒")

    # ========== 第一步：合成基础视频（游戏画面 + 人声 + BGM + 角色 + 字幕，一次编码） ==========
    base_path = output_path.replace(".mp4", "_base.mp4")

    # 构建输入列表
    inputs = ["ffmpeg", "-y", "-i", actual_game_video, "-i", voice_path, "-ss", str(BGM_OFFSET), "-i", bgm_path]
    input_idx = 3

    # 检查是否有角色图片
    has_character = CHARACTER_IMAGE and os.path.exists(CHARACTER_IMAGE)
    if has_character:
        inputs.extend(["-i", CHARACTER_IMAGE])
        input_idx += 1

    # 构建 filter_complex
    filters = []

    # 游戏画面：截取/循环到语音长度
    if video_dur < voice_dur:
        filters.append(f"[0:v]loop=loop=-1:size=32000:start=0,trim=duration={voice_dur},setpts=PTS-STARTPTS[bg]")
    else:
        filters.append(f"[0:v]trim=duration={voice_dur},setpts=PTS-STARTPTS[bg]")

    # 音频混合
    filters.append(f"[1:a]volume={VOICE_VOLUME}[voice]")
    bgm_dur = get_media_duration(bgm_path) - BGM_OFFSET
    if bgm_dur < voice_dur:
        filters.append(f"[2:a]aloop=loop=-1:size=2147483647,atrim=duration={voice_dur},volume={BGM_VOLUME}[bgm]")
    else:
        filters.append(f"[2:a]atrim=duration={voice_dur},volume={BGM_VOLUME}[bgm]")
    filters.append(f"[voice][bgm]amix=inputs=2:duration=first:dropout_transition=2[audio_out]")

    # 角色图片叠加
    current_video_label = "[bg]"
    if has_character:
        char_idx = input_idx - 1
        filters.append(f"[{char_idx}:v]scale={CHARACTER_WIDTH}:-1[char]")
        filters.append(f"[bg][char]overlay=10:H-h[with_char]")
        current_video_label = "[with_char]"

    # 字幕烧录
    if subtitle_path:
        simple_ass = os.path.join(TEMP_DIR, "sub.ass")
        if subtitle_path != simple_ass:
            shutil.copy2(subtitle_path, simple_ass)
        # 相对于项目根目录（ffmpeg cwd）
        rel_ass = os.path.relpath(simple_ass, os.path.dirname(os.path.abspath(__file__))).replace("\\", "/")
        filters.append(f"{current_video_label}subtitles='{rel_ass}'[subbed]")
        final_video_label = "[subbed]"
    else:
        final_video_label = current_video_label

    # 拼接 filter
    filter_complex = ";".join(filters) + f";{final_video_label}[audio_out]concat=n=1:v=1:a=1[outv][outa]"

    cmd = inputs + [
        "-filter_complex", filter_complex,
        "-map", "[outv]",
        "-map", "[outa]",
        "-c:v", "libx264",
        "-preset", "medium",
        "-crf", "23",
        "-c:a", "aac",
        "-b:a", "192k",
        "-r", "30",
        "-pix_fmt", "yuv420p",
        base_path
    ]

    print("[合成] 正在合成视频（游戏+人声+BGM+角色+字幕）...")
    result = subprocess.run(cmd, capture_output=True, text=True, encoding="utf-8", errors="replace",
                           cwd=os.path.dirname(os.path.abspath(__file__)))
    if result.returncode != 0:
        print(f"[警告] 合成失败，尝试简化模式:\n{result.stderr[-300:]}")
        # 回退：只做基础合成（无角色、无字幕）
        fallback_cmd = [
            "ffmpeg", "-y",
            "-i", actual_game_video,
            "-i", voice_path,
            "-ss", str(BGM_OFFSET), "-i", bgm_path,
            "-filter_complex",
            f"[0:v]trim=duration={voice_dur},setpts=PTS-STARTPTS[bg];"
            f"[1:a]volume={VOICE_VOLUME}[voice];"
            f"[2:a]atrim=duration={voice_dur},volume={BGM_VOLUME}[bgm];"
            f"[voice][bgm]amix=inputs=2:duration=first:dropout_transition=2[audio_out];"
            f"[bg][audio_out]concat=n=1:v=1:a=1[outv][outa]",
            "-map", "[outv]", "-map", "[outa]",
            "-c:v", "libx264", "-preset", "medium", "-crf", "23",
            "-c:a", "aac", "-b:a", "192k",
            "-r", "30", "-pix_fmt", "yuv420p",
            base_path
        ]
        r = subprocess.run(fallback_cmd, capture_output=True, text=True, encoding="utf-8", errors="replace",
                          cwd=os.path.dirname(os.path.abspath(__file__)))
        if r.returncode != 0:
            print(f"[错误] 基础合成也失败:\n{r.stderr[-500:]}")
            sys.exit(1)

    current_video = base_path

    # ========== 第二步：插入封面帧 ==========
    cover_image = _get_today_cover()
    if cover_image and os.path.exists(cover_image):
        current_video = _insert_cover_frame(current_video, output_path, cover_image)

    # 最终输出
    if current_video != output_path:
        for retry in range(5):
            try:
                shutil.copy2(current_video, output_path)
                _safe_remove(current_video)
                break
            except PermissionError:
                time.sleep(2)
        else:
            print(f"[警告] 最终输出失败，请手动将 {current_video} 复制为 {output_path}")

    # 清理中间文件
    for suffix in ["_base.mp4", "_cover.mp4", "_with_cover.mp4", "_concat_video.mp4"]:
        tmp = output_path.replace(".mp4", suffix)
        if os.path.exists(tmp):
            _safe_remove(tmp)

    final_dur = get_media_duration(output_path)
    size_mb = os.path.getsize(output_path) / 1024 / 1024
    print(f"[完成] 输出: {output_path}")
    print(f"[完成] 时长: {final_dur:.1f}秒, 大小: {size_mb:.1f}MB")


# ========== 主流程 ==========

def run_full_generation():
    """完整生成流程：TTS 全量生成 + 字幕 + 视频合成。"""
    print("=" * 50)
    print("抖音AI声音克隆短视频 - 完整生成")
    print("=" * 50)

    ensure_dirs()

    # 检查外部依赖
    for tool in ["ffmpeg", "ffprobe"]:
        if shutil.which(tool) is None:
            print(f"[缺少] {tool} 未找到，请安装 ffmpeg 并确保其在 PATH 中")
            sys.exit(1)

    # 检查必要文件
    for path, name in [
        (STORY_FILE, "文案文件"),
        (GAME_VIDEO, "游戏视频"),
        (BGM_FILE, "BGM文件"),
        (REF_AUDIO_PATH, "参考音频"),
    ]:
        if not os.path.exists(path):
            print(f"[缺少] {name}: {path}")
            if name == "BGM文件":
                print("[提示] 请从 https://pixabay.com/music/search/sad%20piano/ 下载一首悲伤钢琴曲")
                print("[提示] 保存到:", BGM_FILE)
            sys.exit(1)
        print(f"[OK] {name}: {Path(path).name}")

    # Step 1: 启动API
    api_proc = start_api_server()

    try:
        # Step 2: 生成语音
        print("\n" + "=" * 50)
        print("Step 1: 生成语音")
        print("=" * 50)
        with open(STORY_FILE, "r", encoding="utf-8") as f:
            story_text = f.read()

        voice_path, segments, para_flags, silence_path = generate_all_voice(story_text)

        # Step 3: 保存分段元数据
        timestamp = time.strftime("%Y%m%d_%H%M%S")
        date_folder = os.path.join(OUTPUT_DIR, time.strftime("%Y%m%d"))
        os.makedirs(date_folder, exist_ok=True)
        segments_json_path = os.path.join(date_folder, "segments.json")
        save_segments_json(STORY_FILE, VOICE_LANG, segments, para_flags, silence_path, segments_json_path)

        # Step 4: 生成字幕
        print("\n" + "=" * 50)
        print("Step 2: 生成字幕")
        print("=" * 50)
        subtitle_path = generate_subtitles_from_segments(segments)

        # Step 5: 合成视频
        print("\n" + "=" * 50)
        print("Step 3: 合成视频")
        print("=" * 50)
        output_path = os.path.join(date_folder, f"video_{timestamp}.mp4")
        make_final_video(voice_path, GAME_VIDEO, BGM_FILE, output_path, subtitle_path, GAME_VIDEO_2)

        print("\n" + "=" * 50)
        print("全部完成!")
        print(f"输出文件: {output_path}")
        print(f"分段数据: {segments_json_path}")
        print(f"后续编辑:")
        print(f"  查看分段: python pipeline.py --list {segments_json_path}")
        print(f"  重新生成: python pipeline.py --regen 42 {segments_json_path}")
        print(f"  重建视频: python pipeline.py --rebuild {segments_json_path}")
        print("=" * 50)

    finally:
        # 不关闭API服务器，可能还需要用
        if api_proc:
            print("[提示] API服务器保持运行，手动关闭即可")


def main():
    parser = argparse.ArgumentParser(
        description="抖音AI声音克隆短视频 - 制作流水线",
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog="""使用示例:
  python pipeline.py                          完整生成
  python pipeline.py --list output/story/20260519/segments.json    查看分段
  python pipeline.py --regen 42 output/story/20260519/segments.json    重新生成第42段
  python pipeline.py --regen 42 --text "自定义文本" output/story/...    用自定义文本重新生成
  python pipeline.py --rebuild output/story/20260519/segments.json    从分段数据重建视频
""")
    parser.add_argument("--list", metavar="SEGMENTS_JSON",
                        help="列出所有分段信息")
    parser.add_argument("--regen", type=int, metavar="INDEX",
                        help="重新生成指定分段的 TTS 语音")
    parser.add_argument("--text", type=str, metavar="TEXT",
                        help="自定义文本（配合 --regen 使用，跳过原文）")
    parser.add_argument("--rebuild", metavar="SEGMENTS_JSON",
                        help="从 segments.json 重建视频（跳过 TTS）")
    parser.add_argument("segments_json", nargs="?", metavar="SEGMENTS_JSON",
                        help="segments.json 文件路径（配合 --regen 使用）")

    args = parser.parse_args()

    # 分发到对应的命令
    if args.list:
        cmd_list(args.list)
    elif args.regen is not None:
        if not args.segments_json:
            parser.error("--regen 需要指定 segments_json 路径")
        cmd_regen(args.segments_json, args.regen, custom_text=args.text)
    elif args.rebuild:
        cmd_rebuild(args.rebuild)
    else:
        # 无参数：完整生成
        run_full_generation()


if __name__ == "__main__":
    main()
