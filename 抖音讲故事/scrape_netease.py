"""
网易云音乐热评爬取 → Emo 文案素材库
用法:
  python scrape_netease.py                    # 爬取全部歌单
  python scrape_netease.py --playlist 7454128269   # 爬指定歌单
  python scrape_netease.py --min-likes 500    # 只保留点赞 ≥ 500 的热评
  python scrape_netease.py --export           # 爬完后导出到 scripts/emo/
"""
import os
import sys
import json
import time
import re
import argparse
import hashlib
import subprocess
import requests

# ========== 配置 ==========
API_BASE = "http://127.0.0.1:3000"  # NeteaseCloudMusicApi 本地服务
NPX_PATH = r"C:\Program Files\nodejs\npx.cmd"

# 高质量 emo / 伤感歌单 ID（按播放量降序）
PLAYLIST_IDS = [
    2905900351,   # 失恋必听歌单
    7454128269,   # 深夜emo「孤独」「心碎」「失落」
    7220093295,   # 深夜emo「我真的爱你 句句不轻易」
    2465589957,   # 社会语录必备·极品伤感语录+音乐
    6631303274,   # 一个人听歌，享受这有声的宁静
    4945625321,   # 纯音乐｜丧 网易云抑郁症患者
    397920578,    # 失恋必听·伤感歌曲分手悲伤心失恋
    8511862529,   # 网抑云热歌｜热评10w+华语伤感
    7394269080,   # emo语录（伤感语录合集）
    6860248385,   # 适合下雨天一个人听的歌
    7314273195,   # 电影原声伤感语录
    13859114650,  # 深夜释怀｜独处听的遗憾情歌
    14091577096,  # 适合孤独的时候听
    8214554911,   # 致郁预警！深夜emo独处必备
    5022070477,   # 一个人开车时候适合听的歌
    17866842632,  # 深夜emo伤感歌曲合集
    5086677193,   # 伤感网抑云
    5189164149,   # 网抑云超好听抖音翻唱完整版合集
    7644249748,   # 深夜emo歌单（伤感片段）
    7005008775,   # 温柔且安静的歌
    9313311480,   # 深夜emo「孤独」「痛苦」「难过」
    14229130054,  # 华语流行陪你熬过深夜emo
    13626028115,  # 深夜emo｜遗憾是真的放下也是真的
]

# 过滤规则
MIN_COMMENT_LEN = 15       # 最短字符数
MAX_COMMENT_LEN = 120      # 最长字符数（过长不适合做字幕）
MIN_LIKES = 200             # 最低点赞数

# 输出
DATA_DIR = os.path.join(os.path.dirname(os.path.abspath(__file__)), "data")
RAW_OUTPUT = os.path.join(DATA_DIR, "netease_raw.json")
FILTERED_OUTPUT = os.path.join(DATA_DIR, "netease_filtered.json")
EXPORT_DIR = os.path.join(os.path.dirname(os.path.abspath(__file__)), "scripts", "emo")


# ========== 爬取逻辑 ==========

def get_playlist_tracks(playlist_id):
    """获取歌单内所有歌曲 ID 和名称"""
    try:
        resp = requests.get(f"{API_BASE}/playlist/detail", params={"id": playlist_id}, timeout=10)
        data = resp.json().get("playlist", resp.json().get("result", {}))
        tracks = data.get("tracks", [])
        return [(t["id"], t["name"], t["ar"][0]["name"] if t.get("ar") else "")
                for t in tracks if t.get("id")]
    except Exception as e:
        print(f"  [错误] 获取歌单失败: {e}")
        return []


def get_hot_comments(song_id, limit=100):
    """获取歌曲热评"""
    try:
        resp = requests.get(f"{API_BASE}/comment/music", params={"id": song_id, "limit": limit}, timeout=15)
        data = resp.json()
        hot = data.get("hotComments", [])
        return [{
            "text": c["content"],
            "likes": c.get("likedCount", 0),
            "user": c.get("user", {}).get("nickname", ""),
            "song_id": song_id,
        } for c in hot if c.get("content")]
    except Exception as e:
        print(f"  [错误] 获取热评失败 (song {song_id}): {e}")
        return []


def clean_comment(text):
    """清洗评论文本，去除无意义内容"""
    text = text.strip()
    # 去除纯 emoji / 表情符号行
    text_no_emoji = re.sub(r'[\U00010000-\U0010ffff☀-➿⌀-⏿⭐❤❥❦❧❨❩❪❫❬❭❮❯]', '', text)
    text_no_emoji = re.sub(r'\s+', '', text_no_emoji)
    if len(text_no_emoji) < 5:
        return None
    # 去除 URL
    text = re.sub(r'https?://\S+', '', text)
    # 去除 @用户
    text = re.sub(r'@\S+', '', text)
    text = text.strip()
    if not text:
        return None
    return text


def comment_fingerprint(text):
    """生成去重指纹（去除空白和标点后取 MD5）"""
    clean = re.sub(r'[\s\W]+', '', text)
    return hashlib.md5(clean.encode("utf-8")).hexdigest()


def scrape_all(playlist_ids, min_likes=MIN_LIKES, api_proc=None):
    """爬取所有歌单的热评"""
    all_comments = []
    seen_fingerprints = set()

    for i, pid in enumerate(playlist_ids):
        print(f"[{i+1}/{len(playlist_ids)}] 歌单 {pid} ...")
        tracks = get_playlist_tracks(pid)
        print(f"  找到 {len(tracks)} 首歌曲")
        time.sleep(0.5)

        for j, (sid, sname, artist) in enumerate(tracks):
            # 检查 API 是否存活，挂了就重启
            if not check_api_running():
                print("  [重启] API 服务已断开，正在重启...")
                if api_proc:
                    try: api_proc.terminate()
                    except: pass
                time.sleep(2)
                api_proc = start_api_server()
                time.sleep(2)

            comments = get_hot_comments(sid)
            time.sleep(1)  # 加大间隔避免被封

            for c in comments:
                text = clean_comment(c["text"])
                if not text:
                    continue
                if len(text) < MIN_COMMENT_LEN or len(text) > MAX_COMMENT_LEN:
                    continue
                if c["likes"] < min_likes:
                    continue

                fp = comment_fingerprint(text)
                if fp in seen_fingerprints:
                    continue
                seen_fingerprints.add(fp)

                all_comments.append({
                    "text": text,
                    "likes": c["likes"],
                    "song": f"{sname} - {artist}",
                    "playlist_id": pid,
                })

        print(f"  累计 {len(all_comments)} 条去重后文案")

    return all_comments, api_proc


def save_results(comments):
    """保存爬取结果"""
    os.makedirs(DATA_DIR, exist_ok=True)

    # 保存原始结果
    with open(RAW_OUTPUT, "w", encoding="utf-8") as f:
        json.dump(comments, f, ensure_ascii=False, indent=2)
    print(f"[保存] 原始数据: {RAW_OUTPUT} ({len(comments)} 条)")

    # 按点赞排序
    sorted_comments = sorted(comments, key=lambda x: -x["likes"])
    with open(FILTERED_OUTPUT, "w", encoding="utf-8") as f:
        json.dump(sorted_comments, f, ensure_ascii=False, indent=2)
    print(f"[保存] 排序数据: {FILTERED_OUTPUT}")

    return sorted_comments


def export_to_emo(comments, max_count=100):
    """导出到 scripts/emo/ 目录，每条文案一个文件"""
    os.makedirs(EXPORT_DIR, exist_ok=True)

    # 获取已有文件编号
    existing = [f for f in os.listdir(EXPORT_DIR) if f.endswith(".txt")]
    max_num = 0
    for f in existing:
        m = re.match(r'(\d+)', f)
        if m:
            max_num = max(max_num, int(m.group(1)))

    exported = 0
    for c in comments[:max_count]:
        max_num += 1
        filename = f"{max_num:02d}_netease.txt"
        filepath = os.path.join(EXPORT_DIR, filename)
        with open(filepath, "w", encoding="utf-8") as f:
            f.write(c["text"])
        exported += 1

    print(f"[导出] 已导出 {exported} 条到 {EXPORT_DIR}")


def load_existing():
    """加载已爬取的数据"""
    if os.path.exists(FILTERED_OUTPUT):
        with open(FILTERED_OUTPUT, "r", encoding="utf-8") as f:
            return json.load(f)
    return []


def check_api_running():
    """检查 NeteaseCloudMusicApi 是否已运行"""
    try:
        resp = requests.get(f"{API_BASE}/", timeout=3)
        return resp.status_code == 200
    except:
        return False


def start_api_server():
    """启动 NeteaseCloudMusicApi 本地服务"""
    if check_api_running():
        print("[OK] NeteaseCloudMusicApi 已在运行")
        return None
    print("[启动] 正在启动 NeteaseCloudMusicApi ...")
    proc = subprocess.Popen(
        [NPX_PATH, "NeteaseCloudMusicApi", "-p", "3000"],
        stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
    )
    for _ in range(20):
        time.sleep(1)
        if check_api_running():
            print("[OK] API 服务已启动")
            return proc
        if proc.poll() is not None:
            print("[错误] API 服务启动失败")
            sys.exit(1)
    print("[超时] API 服务启动超时")
    sys.exit(1)


# ========== 主流程 ==========

def main():
    parser = argparse.ArgumentParser(
        description="网易云热评爬取 → Emo 文案素材库",
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog="""
使用示例:
  python scrape_netease.py                    爬取全部歌单
  python scrape_netease.py --playlist 7454128269   爬指定歌单
  python scrape_netease.py --min-likes 500    只保留点赞 ≥ 500
  python scrape_netease.py --export           导出到 scripts/emo/
  python scrape_netease.py --export --max 50  导出前 50 条
  python scrape_netease.py --stats            查看已有数据统计
""")
    parser.add_argument("--playlist", type=int, nargs="+",
                        help="指定歌单 ID（可多个）")
    parser.add_argument("--min-likes", type=int, default=MIN_LIKES,
                        help=f"最低点赞数（默认 {MIN_LIKES}）")
    parser.add_argument("--export", action="store_true",
                        help="爬完后导出到 scripts/emo/")
    parser.add_argument("--max", type=int, default=100,
                        help="导出最大条数（默认 100）")
    parser.add_argument("--stats", action="store_true",
                        help="查看已有数据统计")

    args = parser.parse_args()

    # 查看统计
    if args.stats:
        comments = load_existing()
        if not comments:
            print("还没有爬取数据，先运行 scrape_netease.py")
            return
        print(f"已有文案: {len(comments)} 条")
        likes = [c["likes"] for c in comments]
        print(f"点赞范围: {min(likes)} ~ {max(likes)}")
        print(f"平均点赞: {sum(likes) / len(likes):.0f}")
        print(f"Top 5:")
        for c in comments[:5]:
            print(f"  [{c['likes']:>6} 赞] {c['text'][:50]}...")
        return

    # 确定爬取的歌单
    playlist_ids = args.playlist if args.playlist else PLAYLIST_IDS
    print(f"开始爬取 {len(playlist_ids)} 个歌单，最低点赞 {args.min_likes}...")

    # 启动 API 服务
    api_proc = start_api_server()

    try:
        # 爬取
        comments, api_proc = scrape_all(playlist_ids, min_likes=args.min_likes, api_proc=api_proc)

        if not comments:
            print("[结束] 未爬取到符合条件的文案")
            return

        # 保存
        sorted_comments = save_results(comments)

        # 导出
        if args.export:
            export_to_emo(sorted_comments, max_count=args.max)

        # 汇总
        print(f"\n{'=' * 50}")
        print(f"完成! 共 {len(comments)} 条去重文案")
        print(f"  Top 5:")
        for c in sorted_comments[:5]:
            print(f"    [{c['likes']:>6} 赞] {c['text'][:60]}")
        if not args.export:
            print(f"\n  导出到 scripts/emo/:  python scrape_netease.py --export")
        print(f"{'=' * 50}")
    finally:
        if api_proc:
            api_proc.terminate()
            print("[提示] API 服务已停止")


if __name__ == "__main__":
    main()
