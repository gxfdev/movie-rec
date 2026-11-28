SET NAMES utf8mb4;

-- 注册用户。user_id 为对外使用的 24 位十六进制标识，与 Hive user_hash 对齐。
CREATE TABLE IF NOT EXISTS app_user (
  id            BIGINT       NOT NULL AUTO_INCREMENT,
  user_id       VARCHAR(64)  NOT NULL,
  username      VARCHAR(64)  NOT NULL,
  password_hash VARCHAR(128) NOT NULL,
  salt          VARCHAR(32)  NOT NULL,
  created_at    DATETIME     NOT NULL DEFAULT CURRENT_TIMESTAMP,
  PRIMARY KEY (id),
  UNIQUE KEY uk_username (username),
  UNIQUE KEY uk_user_id (user_id)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4;

CREATE TABLE IF NOT EXISTS app_behavior (
  id         BIGINT      NOT NULL AUTO_INCREMENT,
  user_id    VARCHAR(64) NOT NULL,
  subject_id VARCHAR(32) NOT NULL,
  action     ENUM('click','favorite','rate') NOT NULL,
  value      INT         NOT NULL DEFAULT 1,
  act_date   DATE        NOT NULL,
  created_at DATETIME    NOT NULL DEFAULT CURRENT_TIMESTAMP,
  PRIMARY KEY (id),
  UNIQUE KEY uk_user_movie_action_day (user_id, subject_id, action, act_date),
  KEY idx_user_date (user_id, act_date),
  KEY idx_subject (subject_id)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4;

-- 详情页快照：在线接口不查 Hive；额外字段用于详情展示与内容相似兜底。
CREATE TABLE IF NOT EXISTS movie_snapshot (
  subject_id     VARCHAR(32)  NOT NULL,
  title          VARCHAR(255) NOT NULL,
  original_title VARCHAR(255) DEFAULT NULL,
  year           INT          DEFAULT NULL,
  genres         VARCHAR(255) DEFAULT NULL,
  directors      VARCHAR(512) DEFAULT NULL,
  actors         VARCHAR(1024) DEFAULT NULL,
  countries      VARCHAR(255) DEFAULT NULL,
  languages      VARCHAR(255) DEFAULT NULL,
  duration_min   INT          DEFAULT NULL,
  score          DECIMAL(3,1) DEFAULT NULL,
  rating_count   INT          DEFAULT 0,
  cover_url      VARCHAR(512) DEFAULT NULL,
  detail_url     VARCHAR(512) DEFAULT NULL,
  intro          TEXT,
  updated_at     DATETIME     NOT NULL DEFAULT CURRENT_TIMESTAMP ON UPDATE CURRENT_TIMESTAMP,
  PRIMARY KEY (subject_id),
  KEY idx_year (year),
  KEY idx_score (score),
  KEY idx_rating_count (rating_count),
  KEY idx_title (title)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4;

CREATE TABLE IF NOT EXISTS rec_result (
  user_id    VARCHAR(64) NOT NULL,
  subject_id VARCHAR(32) NOT NULL,
  score      DOUBLE      NOT NULL,
  rank_no    INT         NOT NULL,
  reason     VARCHAR(16) NOT NULL,
  algo_ver   VARCHAR(32) NOT NULL,
  dt         DATE        NOT NULL,
  created_at DATETIME    NOT NULL DEFAULT CURRENT_TIMESTAMP,
  PRIMARY KEY (user_id, dt, rank_no),
  KEY idx_dt (dt),
  KEY idx_user_dt (user_id, dt)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4;

-- 相似影片快照（Redis 丢失时在线兜底；Hive ads.rec_similar 仍是权威结果）
CREATE TABLE IF NOT EXISTS rec_similar (
  subject_id     VARCHAR(32) NOT NULL,
  sim_subject_id VARCHAR(32) NOT NULL,
  similarity     DOUBLE      NOT NULL,
  rank_no        INT         NOT NULL,
  algo           VARCHAR(16) NOT NULL,
  dt             DATE        NOT NULL,
  PRIMARY KEY (subject_id, dt, rank_no),
  KEY idx_dt (dt),
  KEY idx_subject_dt (subject_id, dt)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4;

CREATE TABLE IF NOT EXISTS task_run (
  id          BIGINT      NOT NULL AUTO_INCREMENT,
  task_name   VARCHAR(64) NOT NULL,
  dt          DATE        NOT NULL,
  status      VARCHAR(16) NOT NULL,
  rows_affect BIGINT      DEFAULT 0,
  started_at  DATETIME    NOT NULL,
  finished_at DATETIME    DEFAULT NULL,
  err_msg     VARCHAR(500) DEFAULT NULL,
  PRIMARY KEY (id),
  KEY idx_name_dt (task_name, dt)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4;

CREATE TABLE IF NOT EXISTS eval_report (
  id             BIGINT      NOT NULL AUTO_INCREMENT,
  dt             DATE        NOT NULL,
  algo_ver       VARCHAR(32) NOT NULL,
  metric         VARCHAR(64) NOT NULL,
  metric_value   DOUBLE      NOT NULL,
  baseline_value DOUBLE      DEFAULT NULL,
  delta          DOUBLE      DEFAULT NULL,
  created_at     DATETIME    NOT NULL DEFAULT CURRENT_TIMESTAMP,
  PRIMARY KEY (id),
  UNIQUE KEY uk_dt_algo_metric (dt, algo_ver, metric),
  KEY idx_dt (dt)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4;

-- 真实短评摘要（DWD 层 comment_digest 同步而来，供详情页展示）
CREATE TABLE IF NOT EXISTS movie_review (
  id           BIGINT       NOT NULL AUTO_INCREMENT,
  subject_id   VARCHAR(32)  NOT NULL,
  excerpt      VARCHAR(200) NOT NULL,
  useful_count INT          DEFAULT 0,
  comment_time VARCHAR(32)  DEFAULT NULL,
  PRIMARY KEY (id),
  KEY idx_subject (subject_id)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4;

-- 豆瓣实时榜单名次（ADS 层 chart_movie 同步而来，首页热榜直接读这张表）
CREATE TABLE IF NOT EXISTS movie_chart (
  chart_key  VARCHAR(48) NOT NULL,
  chart_name VARCHAR(64) NOT NULL DEFAULT '',
  rank_no    INT         NOT NULL DEFAULT 0,
  subject_id VARCHAR(32) NOT NULL,
  dt         DATE        NOT NULL,
  created_at DATETIME    NOT NULL DEFAULT CURRENT_TIMESTAMP,
  PRIMARY KEY (chart_key, subject_id),
  KEY idx_key_rank (chart_key, rank_no)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4;

-- 热榜高频同步登记（/stats 的「更新于」读这里的最新完成时间）
CREATE TABLE IF NOT EXISTS sync_log (
  id          BIGINT      NOT NULL AUTO_INCREMENT,
  job         VARCHAR(48) NOT NULL,
  dt          DATE        NOT NULL,
  finished_at DATETIME    NOT NULL DEFAULT CURRENT_TIMESTAMP,
  detail      VARCHAR(255) NOT NULL DEFAULT '',
  PRIMARY KEY (id),
  KEY idx_job_time (job, finished_at)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4;
