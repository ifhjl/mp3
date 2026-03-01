import re
import shutil
import sys
import threading
import tkinter as tk
from tkinter import filedialog, scrolledtext, messagebox
from pathlib import Path
from difflib import SequenceMatcher

try:
    from mutagen.flac import FLAC
    from mutagen.id3 import ID3NoHeaderError
    from mutagen.easyid3 import EasyID3
except ImportError:
    import subprocess
    subprocess.check_call([sys.executable, "-m", "pip", "install", "mutagen"])
    from mutagen.flac import FLAC
    from mutagen.id3 import ID3NoHeaderError
    from mutagen.easyid3 import EasyID3

try:
    from pyncm.apis import cloudsearch as ncm_search
    from pyncm.apis import album as ncm_album
    NCM_AVAILABLE = True
except ImportError:
    NCM_AVAILABLE = False


MUSIC_EXTS = (".flac", ".mp3")

# 只去掉 Remastered / Mono / Stereo / Live，保留 Reprise 等语义词
_REMASTER_RE = re.compile(
    r'\s*[\/,]\s*(remaster(ed)?|remix|mono|stereo|live)\b'
    r'|\s*[\(\[]\s*(remaster(ed)?|remix|mono|stereo|live)\s*[\)\]]',
    re.IGNORECASE,
)
_PUNCT_RE = re.compile(r"[^\w\s]")


# ── 标签读取 ──────────────────────────────────────────────────────────────────

def get_file_tags(file_path: Path) -> dict:
    """返回包含 album / artist / title / track 的字典，缺失字段为 None。"""
    suffix = file_path.suffix.lower()
    tags = {"album": None, "artist": None, "title": None, "track": None}
    try:
        if suffix == ".flac":
            audio = FLAC(file_path)
            tags["album"]  = (audio.get("album",  [None])[0] or "").strip() or None
            tags["artist"] = (audio.get("artist", [None])[0] or "").strip() or None
            tags["title"]  = (audio.get("title",  [None])[0] or "").strip() or None
            raw_track      = audio.get("tracknumber", [None])[0]
        elif suffix == ".mp3":
            try:
                audio = EasyID3(file_path)
                tags["album"]  = (audio.get("album",  [None])[0] or "").strip() or None
                tags["artist"] = (audio.get("artist", [None])[0] or "").strip() or None
                tags["title"]  = (audio.get("title",  [None])[0] or "").strip() or None
                raw_track      = audio.get("tracknumber", [None])[0]
            except ID3NoHeaderError:
                raw_track = None
        else:
            raw_track = None
    except Exception:
        raw_track = None

    if raw_track is not None:
        try:
            tags["track"] = int(str(raw_track).split("/")[0].strip())
        except ValueError:
            pass

    return tags


def sanitize_folder_name(name: str) -> str:
    for ch in r'\/:*?"<>|':
        name = name.replace(ch, "_")
    return name.strip() or "__未知专辑__"


# ── 网易云查询 ────────────────────────────────────────────────────────────────

def normalize_title(title: str) -> str:
    t = _REMASTER_RE.sub("", title)
    t = _PUNCT_RE.sub("", t)
    return t.lower().strip()


def _score_album(ncm_name: str, ncm_artist: str, ncm_size: int,
                 target_album: str, target_artist: str, local_count: int) -> float:
    """计算网易云专辑与本地专辑的匹配分（0~1）。"""
    title_sim = SequenceMatcher(None,
                                ncm_name.lower(),
                                target_album.lower()).ratio()
    # 艺术家不匹配直接低分
    if target_artist:
        artist_sim = SequenceMatcher(None,
                                     ncm_artist.lower(),
                                     target_artist.lower()).ratio()
        if artist_sim < 0.4:
            return 0.0
    count_sim = (1.0 - abs(ncm_size - local_count) /
                 max(ncm_size, local_count, 1)) if ncm_size else 0.0
    return title_sim * 0.6 + count_sim * 0.4


def find_ncm_release(artist: str, album: str, sample_title: str,
                     local_count: int, log) -> tuple:
    """
    查询网易云，返回 (num_discs, [(cd_key, track_no, title), ...])。
    cd_key 是排序后的碟号字符串（如 '01'、'02'）。
    失败时返回 (None, None)。
    """
    if not NCM_AVAILABLE:
        log("    [pyncm 未安装，无法查询网易云]")
        return None, None

    album_id = None
    best_name = ""

    # ── 第一轮：按专辑名搜索 ──────────────────────────────────────────────
    try:
        res = ncm_search.GetSearchResult(
            keyword=f"{album} {artist}".strip(),
            stype=10, limit=10,
        )
        candidates = res.get("result", {}).get("albums", [])
    except Exception as e:
        log(f"    [专辑搜索异常: {e}]")
        candidates = []

    best_score = 0.0
    for a in candidates:
        sc = _score_album(
            a["name"], a["artist"]["name"], a.get("size", 0),
            album, artist, local_count,
        )
        if sc > best_score:
            best_score, album_id, best_name = sc, a["id"], a["name"]

    # ── 第二轮：用样本曲目名回查，作为兜底 ──────────────────────────────
    if best_score < 0.6 and sample_title:
        log("    [专辑搜索置信度低，尝试单曲回查...]")
        try:
            res2 = ncm_search.GetSearchResult(
                keyword=f"{sample_title} {artist}".strip(),
                stype=1, limit=10,
            )
            for s in res2.get("result", {}).get("songs", []):
                al = s["al"]
                sc = _score_album(
                    al["name"], artist, 0,
                    album, artist, local_count,
                )
                if sc > best_score:
                    best_score, album_id, best_name = sc, al["id"], al["name"]
        except Exception as e:
            log(f"    [单曲回查异常: {e}]")

    if album_id is None or best_score < 0.4:
        log("    [未找到可信匹配，跳过]")
        return None, None

    log(f"    → 《{best_name}》  (score={best_score:.2f})")

    # ── 获取专辑详情 ──────────────────────────────────────────────────────
    try:
        detail = ncm_album.GetAlbumInfo(album_id)
        songs = detail.get("songs", [])
    except Exception as e:
        log(f"    [获取专辑详情失败: {e}]")
        return None, None

    if not songs:
        return None, None

    # cd 字段是字符串，按字典序排序后映射为 disc 编号
    all_cds = sorted(set(s.get("cd", "1") or "1" for s in songs))
    cd_to_disc = {cd: i + 1 for i, cd in enumerate(all_cds)}
    num_discs = len(all_cds)

    ncm_tracks = [
        (cd_to_disc[s.get("cd", "1") or "1"], s["no"], s["name"])
        for s in songs
    ]

    return num_discs, ncm_tracks


def match_to_disc(local_title: str, ncm_tracks: list) -> tuple:
    """返回 (disc_num_int, track_no, score)，找到与 local_title 最相似的网易云曲目。"""
    norm = normalize_title(local_title)
    best = (1, 1, 0.0)
    for disc, no, ncm_title in ncm_tracks:
        score = SequenceMatcher(None, normalize_title(ncm_title), norm).ratio()
        if score > best[2]:
            best = (disc, no, score)
    return best


# ── 树状图 ───────────────────────────────────────────────────────────────────

def render_tree(source: Path, plan: dict) -> str:
    """
    plan: {dest_dir (绝对 Path): [filename_str, ...]}
    返回 Unicode 树状字符串。
    """
    def make_node():
        return {"__files__": [], "__subs__": {}}

    root = make_node()
    for dest_dir, files in plan.items():
        try:
            parts = dest_dir.relative_to(source).parts
        except ValueError:
            continue
        node = root
        for part in parts:
            node["__subs__"].setdefault(part, make_node())
            node = node["__subs__"][part]
        node["__files__"].extend(files)

    lines = [str(source) + "/"]

    def walk(node, prefix=""):
        subs  = sorted(node["__subs__"])
        files = sorted(node["__files__"])
        items = [(n, True) for n in subs] + [(f, False) for f in files]
        for i, (name, is_dir) in enumerate(items):
            last      = i == len(items) - 1
            connector = "└── " if last else "├── "
            extender  = "    " if last else "│   "
            lines.append(prefix + connector + (name + "/" if is_dir else name))
            if is_dir:
                walk(node["__subs__"][name], prefix + extender)

    walk(root)
    return "\n".join(lines)


def write_tree_file(source: Path, plan: dict, label: str, log) -> None:
    """渲染树并写入 source/_预览_{label}.txt，并把路径打印到日志。"""
    text = render_tree(source, plan)
    out_path = source / f"_预览_{label}.txt"
    out_path.write_text(text, encoding="utf-8")
    log(f"\n树状图已保存 -> {out_path}")


# ── 第一步：按专辑分类 ────────────────────────────────────────────────────────

def classify_by_album(source_dir: str, dry_run: bool, log, on_done):
    source = Path(source_dir).resolve()
    if not source.is_dir():
        log(f"路径不存在或不是目录: {source}")
        on_done()
        return

    music_files = [
        f for f in source.iterdir()
        if f.is_file() and f.suffix.lower() in MUSIC_EXTS
    ]

    if not music_files:
        log("当前目录下没有找到 FLAC 或 MP3 文件。")
        on_done()
        return

    log(f"共找到 {len(music_files)} 个音乐文件，扫描标签中...\n")

    moved = 0
    skipped = 0
    dry_plan: dict = {}  # dest_dir -> [filename, ...]  仅 dry_run 时使用

    for file in sorted(music_files):
        tags = get_file_tags(file)
        album = tags["album"] or "__未知专辑__"
        folder_name = sanitize_folder_name(album)
        dest_dir = source / folder_name
        dest_file = dest_dir / file.name

        log(f"  {file.name}")
        log(f"    -> 《{album}》  =>  {folder_name}/")

        if dry_run:
            log("    [演习模式，不实际移动]")
            dry_plan.setdefault(dest_dir, []).append(file.name)
            skipped += 1
            continue

        if dest_file.exists():
            log(f"    [跳过] 目标文件已存在")
            skipped += 1
        else:
            dest_dir.mkdir(parents=True, exist_ok=True)
            shutil.move(str(file), str(dest_file))
            moved += 1

    if dry_run and dry_plan:
        write_tree_file(source, dry_plan, "按专辑分类", log)

    log(f"\n完成。移动: {moved} 个，跳过: {skipped} 个。")
    on_done()


# ── 第二步：查询网易云并分碟 ──────────────────────────────────────────────────

def split_discs_in_albums(source_dir: str, dry_run: bool, log, on_done):
    source = Path(source_dir).resolve()
    if not source.is_dir():
        log(f"路径不存在或不是目录: {source}")
        on_done()
        return

    # 只看直接包含音乐文件的子目录（即第一步分好的专辑文件夹），跳过 .venv/build 等无关目录
    album_dirs = sorted(
        d for d in source.iterdir()
        if d.is_dir()
        and any(f.is_file() and f.suffix.lower() in MUSIC_EXTS for f in d.iterdir())
    )
    if not album_dirs:
        log("当前目录下没有找到含音乐文件的子文件夹（请先执行专辑分类）。")
        on_done()
        return

    log(f"找到 {len(album_dirs)} 个专辑文件夹，逐一查询网易云...\n")

    total_split = 0
    total_moved = 0
    dry_plan: dict = {}  # disc_dir -> [filename, ...]  仅 dry_run 时使用

    for album_dir in album_dirs:
        music_files = sorted(
            f for f in album_dir.iterdir()
            if f.is_file() and f.suffix.lower() in MUSIC_EXTS
        )

        first_tags = get_file_tags(music_files[0])
        artist       = first_tags["artist"] or ""
        album        = first_tags["album"]  or album_dir.name
        sample_title = first_tags["title"]  or ""

        log(f"《{album_dir.name}》  ({len(music_files)} 首)")
        log(f"  艺术家: {artist or '(未知)'}  |  查询网易云...")

        num_discs, ncm_tracks = find_ncm_release(
            artist, album, sample_title, len(music_files), log
        )

        if ncm_tracks is None:
            log("  -> 跳过\n")
            continue

        log(f"  -> {num_discs} 张碟，网易共 {len(ncm_tracks)} 首")

        if num_discs <= 1:
            log("  -> 单碟专辑，无需拆分\n")
            continue

        # 为每个本地文件匹配碟号
        assignments: list[tuple[Path, int, int, float]] = []
        low_confidence = False
        for f in music_files:
            title = get_file_tags(f)["title"] or f.stem
            disc_num, track_no, score = match_to_disc(title, ncm_tracks)
            if score < 0.5:
                low_confidence = True
            assignments.append((f, disc_num, track_no, score))
            log(f"    {f.name}")
            log(f"      -> disc{disc_num} / track{track_no:>2}  (score={score:.2f})")

        if low_confidence:
            log("  [警告] 部分曲目匹配置信度较低，请人工确认")

        discs_used = {d for _, d, _, _ in assignments}
        if len(discs_used) <= 1:
            log("  -> 所有文件匹配到同一张碟，无需拆分\n")
            continue

        log(f"  -> 拆分为 {len(discs_used)} 个碟文件夹")
        total_split += 1

        for f, disc_num, _, _ in assignments:
            disc_dir = album_dir / f"disc{disc_num}"
            if dry_run:
                dry_plan.setdefault(disc_dir, []).append(f.name)
            else:
                disc_dir.mkdir(parents=True, exist_ok=True)
                shutil.move(str(f), str(disc_dir / f.name))
                total_moved += 1
        log("")

    if dry_run:
        if dry_plan:
            write_tree_file(source, dry_plan, "分碟", log)
        log(f"完成（演习模式）。发现 {total_split} 个需要拆碟的专辑。")
    else:
        log(f"完成。拆碟: {total_split} 个专辑，移动: {total_moved} 个文件。")
    on_done()


# ── GUI ───────────────────────────────────────────────────────────────────────

class App(tk.Tk):
    def __init__(self):
        super().__init__()
        self.title("音乐按专辑分类")
        self.resizable(False, False)
        self._build_ui()

    def _build_ui(self):
        pad = {"padx": 10, "pady": 6}

        path_frame = tk.Frame(self)
        path_frame.pack(fill="x", **pad)
        tk.Label(path_frame, text="音乐文件夹:").pack(side="left")
        self.path_var = tk.StringVar()
        tk.Entry(path_frame, textvariable=self.path_var, width=45).pack(side="left", padx=(6, 4))
        tk.Button(path_frame, text="浏览...", command=self._browse).pack(side="left")

        opt_frame = tk.Frame(self)
        opt_frame.pack(fill="x", padx=10)
        self.dry_var = tk.BooleanVar()
        tk.Checkbutton(opt_frame, text="演习模式（只预览，不移动文件）",
                       variable=self.dry_var).pack(side="left")

        btn_frame = tk.Frame(self)
        btn_frame.pack(pady=(4, 2))
        self.btn_album = tk.Button(btn_frame, text="① 按专辑分类", width=16,
                                   command=self._run_album)
        self.btn_album.pack(side="left", padx=6)
        self.btn_disc = tk.Button(btn_frame, text="② 检测并分碟", width=16,
                                  command=self._run_disc)
        self.btn_disc.pack(side="left", padx=6)

        self.log_box = scrolledtext.ScrolledText(self, width=70, height=22,
                                                  state="disabled",
                                                  font=("Consolas", 9))
        self.log_box.pack(padx=10, pady=(0, 10))

    def _browse(self):
        folder = filedialog.askdirectory(title="选择音乐文件夹")
        if folder:
            self.path_var.set(folder)

    def _log(self, msg: str):
        self.log_box.configure(state="normal")
        self.log_box.insert("end", msg + "\n")
        self.log_box.see("end")
        self.log_box.configure(state="disabled")

    def _get_path(self):
        path = self.path_var.get().strip()
        if not path:
            messagebox.showwarning("提示", "请先选择音乐文件夹。")
            return None
        return path

    def _lock(self):
        self.btn_album.configure(state="disabled")
        self.btn_disc.configure(state="disabled")

    def _unlock(self):
        self.btn_album.configure(state="normal")
        self.btn_disc.configure(state="normal")

    def _start(self, fn, label: str):
        path = self._get_path()
        if path is None:
            return
        self._lock()
        self.log_box.configure(state="normal")
        self.log_box.delete("1.0", "end")
        self.log_box.configure(state="disabled")
        dry = self.dry_var.get()
        if dry:
            self._log("=== 演习模式（不会实际移动文件）===\n")
        self._log(f"--- {label} ---\n")

        def on_done():
            self.after(0, self._unlock)

        threading.Thread(
            target=fn,
            args=(path, dry,
                  lambda m: self.after(0, lambda msg=m: self._log(msg)),
                  on_done),
            daemon=True,
        ).start()

    def _run_album(self):
        self._start(classify_by_album, "按专辑分类")

    def _run_disc(self):
        self._start(split_discs_in_albums, "检测并分碟（网易云）")


if __name__ == "__main__":
    app = App()
    app.mainloop()
