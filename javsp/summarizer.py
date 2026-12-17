"""数据汇总：多源数据合并、女优别名解析"""

import json
import logging

from javsp.config import Cfg, UseJavDBCover
from javsp.datatype import Movie, MovieInfo
from javsp.func import remove_trail_actor_in_title
from javsp.lib import resource_path

logger = logging.getLogger(__name__)

# 女优别名映射表（全局状态，由 load_actress_aliases 加载）
actressAliasMap: dict = {}

# 由汇总/命名阶段自身生成的字段，不参与跨来源的数据合并
OUTPUT_ONLY_FIELDS = {"covers", "big_covers", "field_sources", "nfo_title", "title_break", "ori_title_break", "label"}

# 取值为0/空即视为没有数据的字段（部分站点无评分时返回0，此时应继续尝试其他来源）
ZERO_MEANS_MISSING = {"score"}


def load_actress_aliases():
    """加载女优别名映射表"""
    global actressAliasMap
    if Cfg().crawler.normalize_actress_name:
        actressAliasFilePath = resource_path("data/actress_alias.json")
        with open(actressAliasFilePath, encoding="utf-8") as file:
            actressAliasMap = json.load(file)


def resolve_alias(name):
    """将别名解析为固定的名字"""
    for fixedName, aliases in actressAliasMap.items():
        if name in aliases:
            return fixedName
    return name  # 如果找不到别名对应的固定名字，则返回原名


def _has_value(field: str, value) -> bool:
    """判断某个来源的字段取值是否算作"有值"

    None 一律视为缺值；布尔字段的 False 是有效结论（如 uncensored=False 表示有码）；
    字符串/列表/字典要求非空，避免空串和空列表被当作数据采用。
    """
    if value is None:
        return False
    if isinstance(value, bool):
        return True
    if field in ZERO_MEANS_MISSING:
        return bool(value)
    if isinstance(value, str):
        return bool(value.strip())
    if isinstance(value, (list, dict, set)):
        return bool(value)
    return True


def _source_view(info: MovieInfo, fields: list[str]) -> dict:
    """生成用于合并的字段快照

    标题清洗发生在快照上，不改写来源对象：保留各站的原始数据便于追溯和排查。
    """
    view = {field: getattr(info, field) for field in fields}
    if Cfg().summarizer.title.remove_trailing_actor_name:
        view["title"] = remove_trail_actor_in_title(view["title"], view["actress"])
    return view


def _precedence(field: str, sources: list[str]) -> list[str]:
    """生成某字段的来源优先级：配置中显式列出的抓取器在前，其余沿用抓取顺序"""
    preferred = [i for i in Cfg().crawler.field_precedence.get(field, []) if i in sources]
    return preferred + [i for i in sources if i not in preferred]


def info_summary(movie: Movie, all_info: dict[str, MovieInfo]):
    """按字段级优先级汇总多个来源的数据生成最终数据

    每个字段独立地在优先级序列上取第一个有值的来源，字段之间互不影响；
    同一字段在多个来源间取值不一致时只选取、不混合，并给出提示。
    """
    final_info = MovieInfo(movie)
    fields = [i for i in MovieInfo.get_merge_fields() if i not in OUTPUT_ONLY_FIELDS]
    sources = list(all_info)
    # 先在副本上完成标题清洗等预处理，合并过程只读这些快照
    views = {name: _source_view(info, fields) for name, info in all_info.items()}
    field_sources = {}  # 记录每个字段最终采用了哪个来源
    disagreements = {}  # 取值不一致的字段: 字段名: {来源: 取值}

    ########## 逐字段按优先级选取（封面地址需要收集所有来源，放到后面单独处理） ##########
    for attr in fields:
        if attr in ("cover", "big_cover"):
            continue
        providers = [name for name in _precedence(attr, sources) if _has_value(attr, views[name][attr])]
        if not providers:
            continue
        chosen = providers[0]
        setattr(final_info, attr, views[chosen][attr])
        field_sources[attr] = chosen
        if any(views[name][attr] != views[chosen][attr] for name in providers[1:]):
            disagreements[attr] = {name: views[name][attr] for name in providers}

    if disagreements:
        detail = ", ".join(f"{attr}({'/'.join(values)})" for attr, values in disagreements.items())
        log = logger.warning if Cfg().crawler.warn_field_conflict else logger.debug
        log(f"以下字段在各来源间取值不一致，已按优先级选取: {detail}")
        for attr, values in disagreements.items():
            logger.debug(f"字段'{attr}'各来源取值: " + "; ".join(f"{name}={value!r}" for name, value in values.items()))

    ########## 按优先级收集各来源的封面地址（保留所有来源，供下载失败时回退） ##########
    covers, big_covers = [], []
    cover_src = {}  # 封面url -> 来源，用于记录最终采用的封面出自哪个站点
    for attr, bucket in (("cover", covers), ("big_cover", big_covers)):
        for name in _precedence(attr, sources):
            url = views[name][attr]
            if url and (url not in bucket) and (url not in cover_src):
                bucket.append(url)
                cover_src[url] = name
    # 使用网站的番号作为番号
    if Cfg().crawler.respect_site_avid:
        id_weight = {}
        for name, data in all_info.items():
            if data.title:
                if movie.dvdid:
                    id_weight.setdefault(data.dvdid, []).append(name)
                else:
                    id_weight.setdefault(data.cid, []).append(name)
        # 根据权重选择最终番号
        if id_weight:
            id_weight = {k: v for k, v in sorted(id_weight.items(), key=lambda x: len(x[1]), reverse=True)}
            final_id = list(id_weight.keys())[0]
            original_id = movie.dvdid or movie.cid
            if final_id and final_id != original_id:
                logger.debug(f"番号更正: '{original_id}' -> '{final_id}' (来源: {', '.join(id_weight[final_id])})")
            if movie.dvdid:
                final_info.dvdid = final_id
            else:
                final_info.cid = final_id
    else:
        logger.debug(f"respect_site_avid=False, 保留文件名识别的番号: '{movie.dvdid or movie.cid}'")
    # javdb封面有水印，优先采用其他站点的封面
    javdb_cover = getattr(all_info.get("javdb"), "cover", None)
    if javdb_cover is not None:
        match Cfg().crawler.use_javdb_cover:
            case UseJavDBCover.fallback:
                if javdb_cover in covers:
                    covers.remove(javdb_cover)
                    covers.append(javdb_cover)
            case UseJavDBCover.no:
                if javdb_cover in covers:
                    covers.remove(javdb_cover)

    final_info.covers = covers
    final_info.big_covers = big_covers
    # 对cover和big_cover赋值，避免后续检查必须字段时出错
    if covers:
        final_info.cover = covers[0]
        field_sources["cover"] = cover_src.get(covers[0], "")
    if big_covers:
        final_info.big_cover = big_covers[0]
        field_sources["big_cover"] = cover_src.get(big_covers[0], "")
    ########## 部分字段放在最后进行检查 ##########
    # genre 可能还要追加本地判断出的标签，先确保有值
    if final_info.genre is None:
        final_info.genre = []
    if movie.hard_sub:
        final_info.genre.append("内嵌字幕")
    if movie.uncensored:
        final_info.genre.append("无码流出/破解")

    # 女优别名固定
    if Cfg().crawler.normalize_actress_name and final_info.actress:
        final_info.actress = [resolve_alias(i) for i in final_info.actress]
        if final_info.actress_pics:
            final_info.actress_pics = {resolve_alias(key): value for key, value in final_info.actress_pics.items()}

    # 检查是否所有必需的字段都已经获得了值
    missing_keys = [attr for attr in Cfg().crawler.required_keys if not getattr(final_info, attr, None)]
    if missing_keys:
        logger.error(f"所有抓取器均未获取到字段: {missing_keys}，抓取失败")
        return missing_keys
    # 必需字段均已获得了值：将最终的数据附加到movie
    final_info.field_sources = field_sources
    movie.info = final_info
    return None
