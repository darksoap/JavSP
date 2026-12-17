"""整理输出的安全性：目标预检、覆盖备份、移动回滚、失败后空目录清理（离线）"""

import os

import pytest

import javsp.datatype as datatype
import javsp.file as file_module
import javsp.processor as processor
from javsp.config import Cfg
from javsp.datatype import Movie, MovieInfo
from javsp.file import backup_for_overwrite, make_output_dir, prune_empty_dirs, restore_backups
from javsp.processor import check_output_targets, generate_names

MODULES = (file_module, datatype, processor)


def patch_cfg(monkeypatch, *, path_updates=None, **summarizer_updates):
    """用调整过的配置副本替换各模块中的Cfg"""
    cfg = Cfg()
    path = cfg.summarizer.path.model_copy(update=path_updates or {})
    summarizer = cfg.summarizer.model_copy(update=dict(summarizer_updates, path=path))
    cfg = cfg.model_copy(update={"summarizer": summarizer})
    for module in MODULES:
        monkeypatch.setattr(module, "Cfg", lambda: cfg)
    return cfg


def write(path, content=b"data"):
    """在给定路径创建文件（含父目录），返回绝对路径"""
    fullpath = os.path.abspath(str(path))
    os.makedirs(os.path.dirname(fullpath), exist_ok=True)
    with open(fullpath, "wb") as file:
        file.write(content)
    return fullpath


def make_movie(files, dvdid="ABC-123"):
    movie = Movie(dvdid)
    movie.files = files
    return movie


# 预检：目标影片已存在时放弃整理，且不覆盖已存在的目标
def test_preflight_rejects_existing_target(monkeypatch, tmp_path):
    patch_cfg(monkeypatch)
    src = write(tmp_path / "src" / "ABC-123.mp4", b"src")
    movie = make_movie([src])
    movie.save_dir = str(tmp_path / "out")
    movie.basename = "ABC-123"
    existing = write(tmp_path / "out" / "ABC-123.mp4", b"already organized")

    with pytest.raises(FileExistsError):
        check_output_targets(movie)

    # 放弃整理不产生副作用：既有目标保持原样，源文件仍在
    with open(existing, "rb") as file:
        assert file.read() == b"already organized"
    assert os.path.isfile(src)


# 预检：多分片影片逐片检查，任一目标被占用即放弃
def test_preflight_checks_each_slice(monkeypatch, tmp_path):
    patch_cfg(monkeypatch)
    src = [write(tmp_path / "src" / f"ABC-123-CD{i}.mp4") for i in (1, 2)]
    movie = make_movie(src)
    movie.save_dir = str(tmp_path / "out")
    movie.basename = "ABC-123"
    write(tmp_path / "out" / "ABC-123-CD2.mp4")

    with pytest.raises(FileExistsError) as e:
        check_output_targets(movie)
    assert "CD2" in str(e.value)


# 预检：文件已经在目标位置（同一路径，或已是同一 inode 的硬链接）不算冲突
def test_preflight_accepts_file_already_in_place(monkeypatch, tmp_path):
    patch_cfg(monkeypatch)
    in_place = write(tmp_path / "out" / "ABC-123.mp4")
    movie = make_movie([in_place])
    movie.save_dir = str(tmp_path / "out")
    movie.basename = "ABC-123"
    assert check_output_targets(movie) is None


# 移动：已在目标位置的文件跳过移动，不报错也不计入回滚清单（重复整理同一影片）
def test_rename_skips_file_already_in_place(monkeypatch, tmp_path):
    patch_cfg(monkeypatch, match_subtitles=False)
    in_place = write(tmp_path / "out" / "ABC-123.mp4", b"organized")
    movie = make_movie([in_place])
    movie.save_dir = str(tmp_path / "out")
    movie.basename = "ABC-123"

    assert movie.rename_files(use_hardlink=False) == []

    with open(in_place, "rb") as file:
        assert file.read() == b"organized"


# 移动：硬链接模式重复运行时，目标已是同一 inode 的硬链接，同样跳过而不是报错
def test_rename_skips_existing_hardlink(monkeypatch, tmp_path):
    patch_cfg(monkeypatch, match_subtitles=False)
    src = write(tmp_path / "src" / "ABC-123.mp4", b"src")
    movie = make_movie([src])
    movie.save_dir = str(tmp_path / "out")
    movie.basename = "ABC-123"
    os.makedirs(movie.save_dir, exist_ok=True)
    os.link(src, os.path.join(movie.save_dir, "ABC-123.mp4"))  # 上一轮已建立的硬链接

    assert movie.rename_files(use_hardlink=True) == []
    assert os.path.isfile(src)


# 预检：不整理文件（原地写元数据）时不做目标冲突检查
def test_preflight_skipped_when_not_moving_files(monkeypatch, tmp_path):
    patch_cfg(monkeypatch, move_files=False)
    src = write(tmp_path / "src" / "ABC-123.mp4")
    movie = make_movie([src])
    movie.save_dir = os.path.dirname(src)
    movie.basename = "ABC-123"
    write(tmp_path / "src" / "ABC-123.mkv")  # 同目录下另一个影片的目标名
    assert check_output_targets(movie) is None


# 回滚：第2片移动失败时把已移动的第1片放回源目录，避免影片被拆成两处
def test_rename_rolls_back_partial_move(monkeypatch, tmp_path):
    patch_cfg(monkeypatch, match_subtitles=False)
    src = [write(tmp_path / "src" / f"ABC-123-CD{i}.mp4", f"cd{i}".encode()) for i in (1, 2)]
    movie = make_movie(src)
    movie.save_dir = str(tmp_path / "out")
    movie.basename = "ABC-123"
    blocked = write(tmp_path / "out" / "ABC-123-CD2.mp4", b"already organized")

    with pytest.raises(FileExistsError):
        movie.rename_files(use_hardlink=False)

    assert os.path.isfile(src[0])  # 第1片已回到源目录
    assert not os.path.exists(os.path.join(movie.save_dir, "ABC-123-CD1.mp4"))
    with open(blocked, "rb") as file:
        assert file.read() == b"already organized"


# 回滚：硬链接模式下失败只删除新建的链接，不动源文件
def test_rename_rolls_back_hardlink(monkeypatch, tmp_path):
    patch_cfg(monkeypatch, match_subtitles=False)
    src = [write(tmp_path / "src" / f"ABC-123-CD{i}.mp4") for i in (1, 2)]
    movie = make_movie(src)
    movie.save_dir = str(tmp_path / "out")
    movie.basename = "ABC-123"
    write(tmp_path / "out" / "ABC-123-CD2.mp4")

    with pytest.raises(FileExistsError):
        movie.rename_files(use_hardlink=True)

    assert os.path.isfile(src[0])
    assert not os.path.exists(os.path.join(movie.save_dir, "ABC-123-CD1.mp4"))


# 回滚：非冲突类失败（磁盘写入出错）同样把已移动的文件恢复回源目录
def test_rename_rolls_back_on_io_error(monkeypatch, tmp_path):
    patch_cfg(monkeypatch, match_subtitles=False)
    src = [write(tmp_path / "src" / f"ABC-123-CD{i}.mp4") for i in (1, 2)]
    movie = make_movie(src)
    movie.save_dir = str(tmp_path / "out")
    movie.basename = "ABC-123"
    os.makedirs(movie.save_dir, exist_ok=True)
    real_move = datatype.shutil.move
    attempts = []

    def flaky_move(src_file, dst_file):
        attempts.append(dst_file)
        if len(attempts) == 2:
            raise OSError("模拟写入失败")
        return real_move(src_file, dst_file)

    monkeypatch.setattr(datatype.shutil, "move", flaky_move)

    with pytest.raises(OSError):
        movie.rename_files(use_hardlink=False)

    assert os.path.isfile(src[0]) and os.path.isfile(src[1])
    assert not os.path.exists(os.path.join(movie.save_dir, "ABC-123-CD1.mp4"))
    assert attempts  # 确认确实走到了第二次移动才失败


# 备份：覆盖前保留旧的NFO/图片，便于回退误覆盖
def test_backup_before_overwrite(monkeypatch, tmp_path):
    cfg = patch_cfg(monkeypatch, backup_on_overwrite=True)
    assert cfg.summarizer.backup_on_overwrite is True
    nfo = write(tmp_path / "out" / "movie.nfo", b"old nfo")
    backup_for_overwrite([nfo, str(tmp_path / "out" / "poster.jpg")])
    assert not os.path.exists(nfo)
    with open(nfo + ".bak", "rb") as file:
        assert file.read() == b"old nfo"

    # 再次备份时旧的 .bak 被新的备份替换，.bak 始终是上一次的内容
    write(tmp_path / "out" / "movie.nfo", b"new nfo")
    backup_for_overwrite([nfo])
    with open(nfo + ".bak", "rb") as file:
        assert file.read() == b"new nfo"


# 备份：配置关闭时保持直接覆盖
def test_backup_can_be_disabled(monkeypatch, tmp_path):
    patch_cfg(monkeypatch, backup_on_overwrite=False)
    nfo = write(tmp_path / "out" / "movie.nfo", b"old nfo")
    backup_for_overwrite([nfo])
    assert os.path.isfile(nfo)
    assert not os.path.exists(nfo + ".bak")


# 失败还原：备份的旧产物在整理失败时回到原路径，已重写的新产物不会被旧数据顶掉
def test_restore_backups_keeps_newly_written_artifacts(monkeypatch, tmp_path):
    patch_cfg(monkeypatch, backup_on_overwrite=True)
    nfo = write(tmp_path / "out" / "movie.nfo", b"old nfo")
    poster = write(tmp_path / "out" / "poster.jpg", b"old poster")
    backups = backup_for_overwrite([nfo, poster])
    assert sorted(backups) == sorted([(nfo + ".bak", nfo), (poster + ".bak", poster)])

    # 封面已重新生成，后续步骤失败：只还原尚未重写的NFO
    write(poster, b"new poster")
    restore_backups(backups)
    with open(nfo, "rb") as file:
        assert file.read() == b"old nfo"
    assert not os.path.exists(nfo + ".bak")
    with open(poster, "rb") as file:
        assert file.read() == b"new poster"
    with open(poster + ".bak", "rb") as file:
        assert file.read() == b"old poster"


# 空目录清理：只删除本次新建且仍为空的目录，其他影片与非空目录保留
def test_prune_empty_dirs_keeps_others(monkeypatch, tmp_path):
    patch_cfg(monkeypatch)
    other = make_output_dir(str(tmp_path / "out" / "演员甲" / "[DEF-456] 另一部"))
    created = make_output_dir(str(tmp_path / "out" / "演员乙" / "[ABC-123] 标题"))
    assert str(tmp_path / "out") not in created  # 已存在的父目录不算本次新建

    prune_empty_dirs(created)
    assert not (tmp_path / "out" / "演员乙").exists()
    assert os.path.isdir(other[-1])

    # 已经写入文件的目录不会被删除
    created2 = make_output_dir(str(tmp_path / "out" / "演员丙" / "[GHI-789] 有内容"))
    write(os.path.join(created2[-1], "movie.nfo"))
    prune_empty_dirs(created2)
    assert os.path.isdir(created2[-1])


def prepared_movie(tmp_path, title):
    """构造一部已完成汇总、准备生成文件名的影片"""
    movie = make_movie([write(tmp_path / "src" / "ABC-123.mp4")])
    movie.info = MovieInfo("ABC-123", title=title, actress=["山本かれん"])
    return movie


def naming_cfg(monkeypatch, tmp_path, length_maximum):
    root = str(tmp_path / "out")
    patch_cfg(
        monkeypatch,
        path_updates={"output_folder_pattern": root + "/[{num}] {title}", "length_maximum": length_maximum},
    )
    return root


# 长度预算：优先保留标点边界内可容纳的最长标题
def test_generate_names_keeps_full_title_when_it_fits(monkeypatch, tmp_path):
    title = "一二三四五六七八九十。十一十二三四五"
    root = naming_cfg(monkeypatch, tmp_path, 500)
    movie = prepared_movie(tmp_path, title)

    generate_names(movie)

    assert os.path.basename(movie.save_dir) == f"[ABC-123] {title}"
    assert movie.nfo_file == os.path.join(movie.save_dir, "movie.nfo")
    assert movie.poster_file == os.path.join(root, "[ABC-123] " + title, "poster.jpg")


# 长度预算：完整标题放不下时退到标点边界的前缀，不截出半个字符
def test_generate_names_falls_back_to_punctuation_prefix(monkeypatch, tmp_path):
    title = "一二三四五六七八九十。十一十二三四五"
    root = str(tmp_path / "out")
    full_path = os.path.abspath(os.path.join(f"{root}/[ABC-123] {title}", "ABC-123.mp4"))
    # 预算只比完整路径少1字节，迫使命名退到更短的标点前缀
    naming_cfg(monkeypatch, tmp_path, len(full_path.encode("utf-8")) - 1)
    movie = prepared_movie(tmp_path, title)

    generate_names(movie)

    assert os.path.basename(movie.save_dir).endswith("一二三四五六七八九十。")
    # NFO 中的标题不随路径截短而丢信息
    assert title in movie.info.nfo_title


# 长度预算：截短标题也无济于事时直接放弃整理，而不是留下超长的路径
def test_generate_names_refuses_impossible_budget(monkeypatch, tmp_path):
    deep = str(tmp_path / "out" / ("固定目录" * 30))
    patch_cfg(
        monkeypatch,
        path_updates={"output_folder_pattern": deep + "/[{num}] {title}", "length_maximum": 120},
    )
    movie = prepared_movie(tmp_path, "很长的标题" * 10)

    with pytest.raises(ValueError) as e:
        generate_names(movie)
    assert "长度预算" in str(e.value)
    # 放弃规划：没有生成任何目标路径，后续步骤也就不会写文件
    assert movie.save_dir is None
    assert movie.nfo_file is None
    assert not os.path.exists(deep)
