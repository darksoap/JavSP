"""数据汇总的字段级优先级与来源追溯（离线，不访问任何站点）"""

import logging

import pytest

import javsp.summarizer as summarizer
from javsp.config import Cfg
from javsp.datatype import Movie, MovieInfo
from javsp.summarizer import info_summary


@pytest.fixture
def use_cfg(monkeypatch):
    """用配置副本替换被测模块中的Cfg

    crawler_updates 为要覆盖的 crawler 段配置项，未覆盖的沿用 config_default.yml。
    """

    def _apply(**crawler_updates):
        cfg = Cfg()
        crawler = cfg.crawler.model_copy(update=crawler_updates)
        cfg = cfg.model_copy(update={"crawler": crawler})
        monkeypatch.setattr(summarizer, "Cfg", lambda: cfg)
        return cfg

    return _apply


def source(**fields):
    """构造一个来源站点的数据"""
    info = MovieInfo("ABC-123")
    for name, value in fields.items():
        setattr(info, name, value)
    return info


def make_movie(dvdid="ABC-123"):
    movie = Movie(dvdid)
    movie.files = [dvdid + ".mp4"]
    return movie


# 未配置优先级时：沿用抓取顺序，第一个有值的来源胜出
def test_precedence_defaults_to_scrape_order(use_cfg):
    use_cfg(field_precedence={})
    movie = make_movie()
    all_info = {
        "avsox": source(title="甲标题", plot="甲简介", cover="a.jpg"),
        "javdb": source(title="乙标题", plot="乙简介", cover="b.jpg"),
    }
    assert info_summary(movie, all_info) is None
    assert movie.info.title == "甲标题"
    assert movie.info.field_sources["title"] == "avsox"


# 配置了字段优先级：该字段改由指定来源提供，其他字段不受影响
def test_field_precedence_overrides_order(use_cfg):
    use_cfg(field_precedence={"title": ["javdb"]})
    movie = make_movie()
    all_info = {
        "avsox": source(title="甲标题", plot="甲简介", cover="a.jpg"),
        "javdb": source(title="乙标题", plot="乙简介", cover="b.jpg"),
    }
    assert info_summary(movie, all_info) is None
    assert movie.info.title == "乙标题"
    assert movie.info.field_sources["title"] == "javdb"
    # 未配置的字段仍是抓取顺序
    assert movie.info.plot == "甲简介"
    assert movie.info.field_sources["plot"] == "avsox"


# 默认配置用 genre: [javdb] 取代了旧代码里写死的"分类优先取javdb"
def test_default_config_keeps_javdb_genre_priority(use_cfg):
    use_cfg()
    assert "javdb" in Cfg().crawler.field_precedence.get("genre", [])
    movie = make_movie()
    all_info = {
        "avsox": source(title="标题", cover="a.jpg", genre=["人妻"]),
        "javdb": source(title="标题", cover="b.jpg", genre=["巨乳", "人妻"]),
    }
    assert info_summary(movie, all_info) is None
    assert movie.info.genre == ["巨乳", "人妻"]
    assert movie.info.field_sources["genre"] == "javdb"


# 空串/空列表/0分不算数据，应继续尝试后面的来源
def test_empty_values_do_not_block_later_sources(use_cfg):
    use_cfg(field_precedence={})
    movie = make_movie()
    all_info = {
        "avsox": source(title="", actress=[], score=0, plot=None, cover="a.jpg"),
        "javdb": source(title="真标题", actress=["山本かれん"], score=8.5, cover="a.jpg"),
    }
    assert info_summary(movie, all_info) is None
    assert movie.info.title == "真标题"
    assert movie.info.score == 8.5
    assert movie.info.actress == ["山本かれん"]
    assert movie.info.field_sources["title"] == "javdb"


# uncensored=False 是有效结论，不能被后面的来源改写
def test_false_is_a_value_for_boolean_fields(use_cfg):
    use_cfg(field_precedence={})
    movie = make_movie()
    all_info = {
        "avsox": source(title="标题", cover="a.jpg", uncensored=False),
        "javdb": source(title="标题", cover="a.jpg", uncensored=True),
    }
    assert info_summary(movie, all_info) is None
    assert movie.info.uncensored is False


# 合并只读取来源快照，标题清洗不再改写各站点的原始数据
def test_merge_does_not_modify_sources(use_cfg):
    use_cfg(field_precedence={})
    assert Cfg().summarizer.title.remove_trailing_actor_name is True
    raw_title = "超人气作品 - 山本かれん"
    info = source(title=raw_title, actress=["山本かれん"], cover="a.jpg")
    movie = make_movie()
    assert info_summary(movie, {"javdb": info}) is None
    # 汇总结果已移除尾部女优名，来源数据保持原样
    assert movie.info.title == "超人气作品"
    assert info.title == raw_title
    assert movie.info.field_sources["title"] == "javdb"


# 封面按优先级收集所有来源的地址（供下载失败时回退），并记录最终封面的出处
def test_covers_are_collected_in_precedence_order(use_cfg):
    use_cfg(field_precedence={"cover": ["mgstage"]})
    movie = make_movie()
    all_info = {
        "avsox": source(title="标题", cover="a.jpg"),
        "mgstage": source(title="标题", cover="m.jpg"),
    }
    assert info_summary(movie, all_info) is None
    assert movie.info.covers == ["m.jpg", "a.jpg"]
    assert movie.info.cover == "m.jpg"
    assert movie.info.field_sources["cover"] == "mgstage"


# javdb封面有水印：默认fallback下把它排到最后，来源记录也随之更正
def test_javdb_cover_is_demoted_under_fallback(use_cfg):
    use_cfg(field_precedence={"cover": ["javdb"]}, use_javdb_cover="fallback")
    movie = make_movie()
    all_info = {
        "avsox": source(title="标题", cover="a.jpg"),
        "javdb": source(title="标题", cover="d.jpg"),
    }
    assert info_summary(movie, all_info) is None
    assert movie.info.covers == ["a.jpg", "d.jpg"]
    assert movie.info.field_sources["cover"] == "avsox"


# 多来源取值不一致时给出提示，并可在配置中降级为debug
def test_conflicting_values_are_reported(use_cfg, caplog):
    use_cfg(field_precedence={})
    all_info = {
        "avsox": source(title="甲标题", cover="a.jpg", publish_date="2023-01-01"),
        "javdb": source(title="乙标题", cover="a.jpg", publish_date="2023-01-02"),
    }
    with caplog.at_level(logging.WARNING):
        info_summary(make_movie(), all_info)
    assert any("取值不一致" in i.message for i in caplog.records)

    caplog.clear()
    use_cfg(field_precedence={}, warn_field_conflict=False)
    with caplog.at_level(logging.WARNING):
        info_summary(make_movie(), dict(all_info))
    assert not any("取值不一致" in i.message for i in caplog.records)


# 必需字段缺失时的返回值与来源不变
def test_missing_required_keys_are_reported(use_cfg):
    use_cfg(field_precedence={})
    movie = make_movie()
    all_info = {"avsox": source(actress=["山本かれん"])}
    assert sorted(info_summary(movie, all_info)) == ["cover", "title"]
    assert movie.info is None
