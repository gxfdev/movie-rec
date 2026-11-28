-- ============================================================
-- MovieRec Hive Schema  V1.0
-- 用法:
--   beeline -u "jdbc:hive2://localhost:10000/default;auth=noSasl" -n root \
--           -f /sql/01_schema.hql
-- ============================================================

SET hive.exec.dynamic.partition=true;
SET hive.exec.dynamic.partition.mode=nonstrict;
SET hive.exec.max.dynamic.partitions=2000;
SET hive.exec.max.dynamic.partitions.pernode=500;

-- ---------------- 数据库 ----------------
CREATE DATABASE IF NOT EXISTS ods COMMENT 'ODS 贴源层' LOCATION '/user/hive/warehouse/ods.db';
CREATE DATABASE IF NOT EXISTS dwd COMMENT 'DWD 明细层' LOCATION '/user/hive/warehouse/dwd.db';
CREATE DATABASE IF NOT EXISTS dws COMMENT 'DWS 汇总层' LOCATION '/user/hive/warehouse/dws.db';
CREATE DATABASE IF NOT EXISTS ads COMMENT 'ADS 应用层' LOCATION '/user/hive/warehouse/ads.db';

-- ============================================================
-- ODS 层：外部表 + TextFile + \001 分隔 + dt 分区
-- ============================================================
CREATE EXTERNAL TABLE IF NOT EXISTS ods.ods_movie (
  subject_id     STRING COMMENT '影片ID',
  title          STRING COMMENT '中文片名',
  original_title STRING COMMENT '原名',
  release_year   INT    COMMENT '上映年份',
  release_date   STRING COMMENT '首映日期 yyyy-MM-dd',
  countries      STRING COMMENT '国家/地区，| 分隔',
  genres         STRING COMMENT '类型，| 分隔',
  languages      STRING COMMENT '语言，| 分隔',
  duration_min   INT    COMMENT '片长(分钟)',
  directors      STRING COMMENT '导演，| 分隔',
  screenwriters  STRING COMMENT '编剧，| 分隔',
  actors         STRING COMMENT '主演，| 分隔，最多20',
  aka            STRING COMMENT '又名，| 分隔',
  imdb_id        STRING COMMENT 'IMDb 编号',
  douban_score   DECIMAL(3,1) COMMENT '评分 0-10',
  score_count    INT    COMMENT '评价人数',
  star_dist      STRING COMMENT '星级分布 5:44.6,4:33.2,...',
  intro          STRING COMMENT '剧情简介',
  cover_url      STRING COMMENT '海报地址',
  detail_url     STRING COMMENT '详情页地址',
  crawl_time     STRING COMMENT '采集时间'
)
COMMENT '影片原始采集'
PARTITIONED BY (dt STRING COMMENT '分区日期')
ROW FORMAT DELIMITED FIELDS TERMINATED BY '\001'
STORED AS TEXTFILE
LOCATION '/warehouse/ods/movie';

CREATE EXTERNAL TABLE IF NOT EXISTS ods.ods_movie_credit (
  subject_id  STRING,
  person_id   STRING,
  person_name STRING,
  credit_type STRING COMMENT 'director/writer/actor',
  role_name   STRING,
  order_no    INT,
  crawl_time  STRING
)
COMMENT '演职员原始'
PARTITIONED BY (dt STRING)
ROW FORMAT DELIMITED FIELDS TERMINATED BY '\001'
STORED AS TEXTFILE
LOCATION '/warehouse/ods/movie_credit';

CREATE EXTERNAL TABLE IF NOT EXISTS ods.ods_user_rating (
  user_hash      STRING COMMENT '用户标识哈希',
  subject_id     STRING,
  rating         INT    COMMENT '1-5 星',
  useful_count   INT,
  comment_time   STRING,
  comment_digest STRING,
  crawl_time     STRING
)
COMMENT '用户评分原始'
PARTITIONED BY (dt STRING)
ROW FORMAT DELIMITED FIELDS TERMINATED BY '\001'
STORED AS TEXTFILE
LOCATION '/warehouse/ods/user_rating';

CREATE EXTERNAL TABLE IF NOT EXISTS ods.ods_crawl_log (  task_id     STRING,
  url         STRING,
  url_type    STRING,
  http_status INT,
  cost_ms     INT,
  retry_times INT,
  result      STRING,
  error_msg   STRING,
  crawl_time  STRING
)
COMMENT '采集日志'
PARTITIONED BY (dt STRING)
ROW FORMAT DELIMITED FIELDS TERMINATED BY '\001'
STORED AS TEXTFILE
LOCATION '/warehouse/ods/crawl_log';

CREATE EXTERNAL TABLE IF NOT EXISTS ods.ods_movie_chart (
  chart_key  STRING COMMENT '豆瓣榜单标识，如 movie_weekly_best',
  chart_name STRING COMMENT '榜单中文名',
  rank_no    INT    COMMENT '榜内名次',
  subject_id STRING COMMENT '影片ID',
  crawl_time STRING COMMENT '采集时间'
)
COMMENT '豆瓣榜单名次原始采集'
PARTITIONED BY (dt STRING)
ROW FORMAT DELIMITED FIELDS TERMINATED BY '\001'
STORED AS TEXTFILE
LOCATION '/warehouse/ods/chart';

-- ============================================================
-- DWD 层：内部表 + ORC + Snappy，全量快照（每日 INSERT OVERWRITE）
-- ============================================================
CREATE TABLE IF NOT EXISTS dwd.dim_movie (
  subject_id     STRING,
  title          STRING,
  original_title STRING,
  release_year   INT,
  release_date   STRING,
  countries      ARRAY<STRING>,
  genres         ARRAY<STRING>,
  languages      ARRAY<STRING>,
  duration_min   INT,
  directors      ARRAY<STRING>,
  screenwriters  ARRAY<STRING>,
  actors         ARRAY<STRING>,
  aka            ARRAY<STRING>,
  imdb_id        STRING,
  douban_score   DECIMAL(3,1),
  score_count    INT,
  star_dist      MAP<STRING,STRING>,
  intro          STRING,
  cover_url      STRING,
  detail_url     STRING,
  crawl_time     STRING,
  etl_date       STRING
)
COMMENT '影片维度表（清洗后全量快照）'
STORED AS ORC
TBLPROPERTIES ('orc.compress'='SNAPPY');

CREATE TABLE IF NOT EXISTS dwd.dim_person (
  person_id   STRING,
  person_name STRING,
  credit_cnt  INT,
  etl_date    STRING
)
COMMENT '人员维度表'
STORED AS ORC
TBLPROPERTIES ('orc.compress'='SNAPPY');

CREATE TABLE IF NOT EXISTS dwd.fact_movie_credit (
  subject_id  STRING,
  person_id   STRING,
  person_name STRING,
  credit_type STRING,
  role_name   STRING,
  order_no    INT,
  etl_date    STRING
)
COMMENT '影片-人员关系事实表'
STORED AS ORC
TBLPROPERTIES ('orc.compress'='SNAPPY');

CREATE TABLE IF NOT EXISTS dwd.fact_user_rating (
  user_hash      STRING,
  subject_id     STRING,
  rating         INT,
  useful_count   INT,
  comment_time   STRING,
  comment_digest STRING,
  etl_date       STRING
)
COMMENT '用户评分事实表（去重后全量快照）'
STORED AS ORC
TBLPROPERTIES ('orc.compress'='SNAPPY');

CREATE TABLE IF NOT EXISTS dwd.dq_report (
  dt            STRING,
  rule_name     STRING,
  total_cnt     BIGINT,
  bad_cnt       BIGINT,
  bad_rate      DOUBLE,
  status        STRING,
  detail        STRING
)
COMMENT '数据质量报告'
STORED AS ORC
TBLPROPERTIES ('orc.compress'='SNAPPY');

-- ============================================================
-- DWS 层
-- ============================================================
CREATE TABLE IF NOT EXISTS dws.movie_stats (
  subject_id    STRING,
  rating_cnt    INT,
  avg_rating    DOUBLE,
  bayes_score   DOUBLE,
  useful_sum    INT,
  last_rating_ts STRING,
  etl_date      STRING
)
COMMENT '影片统计指标'
STORED AS ORC
TBLPROPERTIES ('orc.compress'='SNAPPY');

CREATE TABLE IF NOT EXISTS dws.user_profile (
  user_hash    STRING,
  rating_cnt   INT,
  avg_rating   DOUBLE,
  top_genres   ARRAY<STRING>,
  active_level STRING,
  etl_date     STRING
)
COMMENT '用户偏好画像'
STORED AS ORC
TBLPROPERTIES ('orc.compress'='SNAPPY');

-- ============================================================
-- ADS 层：推荐结果（dt 分区，保留 90 天）
-- ============================================================
CREATE TABLE IF NOT EXISTS ads.rec_result (
  user_id    STRING,
  subject_id STRING,
  score      DOUBLE,
  rank_no    INT,
  reason     STRING,
  algo_ver   STRING
)
COMMENT '个性化推荐结果'
PARTITIONED BY (dt STRING)
STORED AS ORC
TBLPROPERTIES ('orc.compress'='SNAPPY');

CREATE TABLE IF NOT EXISTS ads.rec_similar (
  subject_id     STRING,
  sim_subject_id STRING,
  similarity     DOUBLE,
  rank_no        INT,
  algo           STRING
)
COMMENT '相似影片'
PARTITIONED BY (dt STRING)
STORED AS ORC
TBLPROPERTIES ('orc.compress'='SNAPPY');

CREATE TABLE IF NOT EXISTS ads.rec_hot (
  subject_id  STRING,
  bayes_score DOUBLE,
  rating_cnt  INT,
  rank_no     INT
)
COMMENT '热度榜'
PARTITIONED BY (dt STRING)
STORED AS ORC
TBLPROPERTIES ('orc.compress'='SNAPPY');

CREATE TABLE IF NOT EXISTS ads.chart_movie (
  chart_key  STRING,
  chart_name STRING,
  rank_no    INT,
  subject_id STRING,
  crawl_time STRING
)
COMMENT '豆瓣实时榜单（按日期分区，首页直接消费）'
PARTITIONED BY (dt STRING)
STORED AS ORC
TBLPROPERTIES ('orc.compress'='SNAPPY');

CREATE TABLE IF NOT EXISTS ads.eval_report (
  dt             STRING,
  algo_ver       STRING,
  metric         STRING,
  metric_value   DOUBLE,
  baseline_value DOUBLE,
  delta          DOUBLE
)
COMMENT '离线评估报告'
STORED AS ORC
TBLPROPERTIES ('orc.compress'='SNAPPY');

-- ============================================================
-- Staging 层：Python 侧通过 WebHDFS 写入，再由 Hive 转入 ADS
-- ============================================================
CREATE EXTERNAL TABLE IF NOT EXISTS ods.stg_rec_result (
  user_id    STRING,
  subject_id STRING,
  score      DOUBLE,
  rank_no    INT,
  reason     STRING,
  algo_ver   STRING
)
PARTITIONED BY (dt STRING)
ROW FORMAT DELIMITED FIELDS TERMINATED BY '\001'
STORED AS TEXTFILE
LOCATION '/warehouse/staging/rec_result';

CREATE EXTERNAL TABLE IF NOT EXISTS ods.stg_rec_similar (
  subject_id     STRING,
  sim_subject_id STRING,
  similarity     DOUBLE,
  rank_no        INT,
  algo           STRING
)
PARTITIONED BY (dt STRING)
ROW FORMAT DELIMITED FIELDS TERMINATED BY '\001'
STORED AS TEXTFILE
LOCATION '/warehouse/staging/rec_similar';

CREATE EXTERNAL TABLE IF NOT EXISTS ods.stg_eval_report (
  algo_ver       STRING,
  metric         STRING,
  metric_value   DOUBLE,
  baseline_value DOUBLE,
  delta          DOUBLE
)
PARTITIONED BY (dt STRING)
ROW FORMAT DELIMITED FIELDS TERMINATED BY '\001'
STORED AS TEXTFILE
LOCATION '/warehouse/staging/eval_report';
