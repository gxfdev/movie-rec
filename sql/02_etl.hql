-- 用法:
--   beeline ... --hivevar dt=2026-11-28 -f /sql/02_etl.hql
-- 说明: 为避免 Hive 2.3 对 nullif 的兼容性差异，空串统一用 CASE WHEN 处理。
SET hive.exec.dynamic.partition=true;
SET hive.exec.dynamic.partition.mode=nonstrict;

-- ---------- 1. 影片维度：全历史取最新 crawl_time 去重 ----------
INSERT OVERWRITE TABLE dwd.dim_movie
SELECT
  subject_id,
  trim(title)                                                      AS title,
  CASE WHEN original_title IS NULL OR trim(original_title)='' THEN NULL
       ELSE trim(original_title) END                               AS original_title,
  CASE WHEN release_year BETWEEN 1900 AND 2030 THEN release_year
       ELSE CAST(regexp_extract(release_date,'^(\\d{4})',1) AS INT) END AS release_year,
  CASE WHEN release_date IS NULL OR trim(release_date)='' THEN NULL
       ELSE trim(release_date) END                                 AS release_date,
  CASE WHEN countries IS NULL OR trim(countries)='' THEN array()
       ELSE split(countries,'\\|') END                             AS countries,
  CASE WHEN genres IS NULL OR trim(genres)='' THEN array()
       ELSE split(genres,'\\|') END                                AS genres,
  CASE WHEN languages IS NULL OR trim(languages)='' THEN array()
       ELSE split(languages,'\\|') END                             AS languages,
  CASE WHEN duration_min > 0 AND duration_min < 1200 THEN duration_min ELSE NULL END AS duration_min,
  CASE WHEN directors IS NULL OR trim(directors)='' THEN array()
       ELSE split(directors,'\\|') END                             AS directors,
  CASE WHEN screenwriters IS NULL OR trim(screenwriters)='' THEN array()
       ELSE split(screenwriters,'\\|') END                         AS screenwriters,
  CASE WHEN actors IS NULL OR trim(actors)='' THEN array()
       ELSE split(actors,'\\|') END                                AS actors,
  CASE WHEN aka IS NULL OR trim(aka)='' THEN array()
       ELSE split(aka,'\\|') END                                   AS aka,
  CASE WHEN imdb_id IS NULL OR trim(imdb_id)='' THEN NULL
       ELSE trim(imdb_id) END                                      AS imdb_id,
  CASE WHEN douban_score >= 0 AND douban_score <= 10 THEN douban_score ELSE NULL END AS douban_score,
  CASE WHEN score_count >= 0 THEN score_count ELSE 0 END           AS score_count,
  CASE WHEN star_dist IS NULL OR trim(star_dist)='' THEN map()
       ELSE str_to_map(star_dist,',',':') END                      AS star_dist,
  CASE WHEN intro IS NULL OR trim(intro)='' THEN NULL
       ELSE trim(intro) END                                        AS intro,
  CASE WHEN cover_url IS NULL OR trim(cover_url)='' THEN NULL
       ELSE trim(cover_url) END                                    AS cover_url,
  CASE WHEN detail_url IS NULL OR trim(detail_url)='' THEN NULL
       ELSE trim(detail_url) END                                   AS detail_url,
  crawl_time,
  '${dt}'                                                          AS etl_date
FROM (
  SELECT t.*,
         row_number() OVER (PARTITION BY subject_id ORDER BY crawl_time DESC) AS rn
  FROM ods.ods_movie t
  WHERE subject_id IS NOT NULL AND trim(subject_id) <> ''
) x
WHERE rn = 1;

-- ---------- 2. 人员维度 ----------
INSERT OVERWRITE TABLE dwd.dim_person
SELECT
  person_id,
  max(person_name)  AS person_name,
  count(1)          AS credit_cnt,
  '${dt}'           AS etl_date
FROM ods.ods_movie_credit
WHERE person_id IS NOT NULL AND trim(person_id) <> ''
GROUP BY person_id;

-- ---------- 3. 影片-人员关系 ----------
INSERT OVERWRITE TABLE dwd.fact_movie_credit
SELECT
  subject_id, person_id, person_name, credit_type,
  CASE WHEN role_name IS NULL OR trim(role_name)='' THEN NULL
       ELSE trim(role_name) END AS role_name,
  coalesce(order_no, 999)    AS order_no,
  '${dt}'                    AS etl_date
FROM (
  SELECT t.*,
         row_number() OVER (
           PARTITION BY subject_id, person_id, credit_type
           ORDER BY crawl_time DESC
         ) AS rn
  FROM ods.ods_movie_credit t
  WHERE subject_id IS NOT NULL AND person_id IS NOT NULL
) x
WHERE rn = 1;

-- ---------- 4. 评分事实：按 (user_hash, subject_id) 取最新，过滤非法星级 ----------
INSERT OVERWRITE TABLE dwd.fact_user_rating
SELECT
  user_hash, subject_id, rating, useful_count, comment_time, comment_digest,
  '${dt}' AS etl_date
FROM (
  SELECT t.*,
         row_number() OVER (
           PARTITION BY user_hash, subject_id
           ORDER BY comment_time DESC, crawl_time DESC
         ) AS rn
  FROM ods.ods_user_rating t
  WHERE user_hash IS NOT NULL
    AND subject_id IS NOT NULL
    AND rating BETWEEN 1 AND 5
) x
WHERE rn = 1;

-- ---------- 5. 影片统计（贝叶斯加权，m=500，C=6.9） ----------
INSERT OVERWRITE TABLE dws.movie_stats
SELECT
  m.subject_id,
  coalesce(r.rating_cnt, 0)                                        AS rating_cnt,
  round(coalesce(r.avg_rating, 0), 3)                              AS avg_rating,
  round(
    (coalesce(r.rating_cnt,0) / (coalesce(r.rating_cnt,0) + 500.0)) * coalesce(r.avg_rating, 6.9)
    + (500.0 / (coalesce(r.rating_cnt,0) + 500.0)) * 6.9
  , 4)                                                             AS bayes_score,
  coalesce(r.useful_sum, 0)                                        AS useful_sum,
  r.last_rating_ts,
  '${dt}'                                                          AS etl_date
FROM (SELECT subject_id FROM dwd.dim_movie) m
LEFT JOIN (
  SELECT subject_id,
         count(1)          AS rating_cnt,
         avg(rating) * 2.0 AS avg_rating,   -- 5 星制折算 10 分制
         sum(useful_count) AS useful_sum,
         max(comment_time) AS last_rating_ts
  FROM dwd.fact_user_rating
  GROUP BY subject_id
) r ON m.subject_id = r.subject_id;

-- ---------- 6. 用户画像：评分数、均分、偏好类型 Top3 ----------
INSERT OVERWRITE TABLE dws.user_profile
SELECT
  u.user_hash,
  u.rating_cnt,
  round(u.avg_rating, 3)  AS avg_rating,
  g.top_genres,
  CASE WHEN u.rating_cnt >= 20 THEN 'high'
       WHEN u.rating_cnt >= 5  THEN 'mid'
       ELSE 'low' END      AS active_level,
  '${dt}'                  AS etl_date
FROM (
  SELECT user_hash, count(1) AS rating_cnt, avg(rating) * 2.0 AS avg_rating
  FROM dwd.fact_user_rating
  GROUP BY user_hash
) u
LEFT JOIN (
  SELECT user_hash, collect_set(genre) AS top_genres
  FROM (
    SELECT user_hash, genre,
           row_number() OVER (PARTITION BY user_hash ORDER BY cnt DESC) AS rn
    FROM (
      SELECT r.user_hash, mg.genre, count(1) AS cnt
      FROM dwd.fact_user_rating r
      JOIN (
        SELECT subject_id, genre
        FROM dwd.dim_movie
        LATERAL VIEW explode(genres) gg AS genre
      ) mg ON r.subject_id = mg.subject_id
      GROUP BY r.user_hash, mg.genre
    ) a
  ) b
  WHERE rn <= 3
  GROUP BY user_hash
) g ON u.user_hash = g.user_hash;

-- ---------- 7. 数据质量报告 ----------
INSERT OVERWRITE TABLE dwd.dq_report
SELECT '${dt}' AS dt, 'dim_movie_pk_unique' AS rule_name,
       count(1) AS total_cnt,
       count(1) - count(DISTINCT subject_id) AS bad_cnt,
       round((count(1) - count(DISTINCT subject_id)) / count(1), 6) AS bad_rate,
       CASE WHEN count(1) = count(DISTINCT subject_id) THEN 'PASS' ELSE 'FAIL' END AS status,
       'subject_id 重复检查' AS detail
FROM dwd.dim_movie
UNION ALL
SELECT '${dt}', 'rating_range',
       count(1),
       sum(CASE WHEN rating BETWEEN 1 AND 5 THEN 0 ELSE 1 END),
       round(sum(CASE WHEN rating BETWEEN 1 AND 5 THEN 0 ELSE 1 END) / count(1), 6),
       CASE WHEN sum(CASE WHEN rating BETWEEN 1 AND 5 THEN 0 ELSE 1 END) = 0 THEN 'PASS' ELSE 'FAIL' END,
       'rating 必须在 1-5'
FROM dwd.fact_user_rating
UNION ALL
SELECT '${dt}', 'movie_field_completeness',
       count(1),
       sum(CASE WHEN title IS NULL OR size(genres) = 0 OR size(directors) = 0 THEN 1 ELSE 0 END),
       round(sum(CASE WHEN title IS NULL OR size(genres) = 0 OR size(directors) = 0 THEN 1 ELSE 0 END) / count(1), 6),
       CASE WHEN sum(CASE WHEN title IS NULL OR size(genres) = 0 OR size(directors) = 0 THEN 1 ELSE 0 END) / count(1) < 0.05
            THEN 'PASS' ELSE 'WARN' END,
       'title/genres/directors 完整率需 >= 95%'
FROM dwd.dim_movie;
