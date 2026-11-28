"""真实数据源适配层。

- `tmdb`：官方 API，提供元数据、海报与实时榜单（需 TMDB_API_KEY）
- `movielens`：GroupLens 公开评分数据集，提供真实用户-影片评分矩阵（无需 Key）
- `sync`：把两者归一化为 ODS TSV 并上传 HDFS

三者都不生成任何虚构数据；抓取型来源见 `crawler` 包（遵守 robots.txt 与限速）。
"""

from datasource import movielens, tmdb  # noqa: F401

__all__ = ["movielens", "tmdb"]
