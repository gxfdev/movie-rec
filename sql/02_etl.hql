SET hive.exec.dynamic.partition=true;
SET hive.exec.dynamic.partition.mode=nonstrict;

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
  CASE WHEN languages IS NOT NULL AND trim(languages)<>'' THEN split(languages,'\\|')
       WHEN languages_any IS NOT NULL AND trim(languages_any)<>'' THEN split(languages_any,'\\|')
       ELSE array() END                                             AS languages,
  CASE WHEN duration_min > 0 AND duration_min < 1200 THEN duration_min
       WHEN duration_any > 0 AND duration_any < 1200 THEN duration_any
       ELSE NULL END                                               AS duration_min,
  CASE WHEN directors IS NULL OR trim(directors)='' THEN array()
       ELSE split(directors,'\\|') END                             AS directors,
  CASE WHEN screenwriters IS NULL OR trim(screenwriters)='' THEN array()
       ELSE split(screenwriters,'\\|') END                         AS screenwriters,
  CASE WHEN actors IS NULL OR trim(actors)='' THEN array()
       ELSE split(actors,'\\|') END                                AS actors,
  CASE WHEN aka IS NULL OR trim(aka)='' THEN array()
       ELSE split(aka,'\\|') END                                   AS aka,
  COALESCE(NULLIF(trim(x.imdb_id),''), NULLIF(trim(x.imdb_any),'')) AS imdb_id,
  CASE WHEN douban_score >= 0 AND douban_score <= 10 THEN douban_score ELSE NULL END AS douban_score,
  CASE WHEN score_count >= 0 THEN score_count ELSE 0 END           AS score_count,
  CASE WHEN star_dist IS NULL OR trim(star_dist)='' THEN map()
       ELSE str_to_map(star_dist,',',':') END                      AS star_dist,
  COALESCE(CASE WHEN trim(x.intro) IN ('', '暂无简介', '暂无剧情简介', '暂无') THEN NULL
               ELSE trim(x.intro) END,
            x.intro_any)                                            AS intro,
  COALESCE(NULLIF(trim(x.cover_url),''), x.cover_any)              AS cover_url,
  CASE WHEN detail_url IS NULL OR trim(detail_url)='' THEN NULL
       ELSE trim(detail_url) END                                   AS detail_url,
  crawl_time,
  '${dt}'                                                          AS etl_date
FROM (
  SELECT l.*, a.intro_any, a.cover_any, a.duration_any, a.languages_any, a.imdb_any
  FROM (
    SELECT t.*,
           row_number() OVER (PARTITION BY subject_id ORDER BY crawl_time DESC) AS rn
    FROM ods.ods_movie t
    WHERE subject_id IS NOT NULL AND trim(subject_id) <> ''
  ) l
  JOIN (
    -- 同一部片一天会有多行：榜单卡片行、详情行、补全任务写的行。评分和评价人数以最新一行为准，
    -- 但简介、海报、片长这些字段卡片行是空的，整行覆盖会把后台补好的数据冲掉，
    -- 所以空字段回退到历史出现过的任意一个非空值。豆瓣对未上映新片会把简介写成「暂无简介」，
    -- 这不是简介，按空值处理，否则会盖住别处补到的真实简介。
    SELECT subject_id,
           max(CASE WHEN trim(intro) IS NULL OR trim(intro)='' OR trim(intro) IN ('暂无简介','暂无剧情简介','暂无')
                    THEN NULL ELSE intro END)                                                  AS intro_any,
           max(CASE WHEN cover_url IS NULL OR trim(cover_url)='' THEN NULL ELSE cover_url END) AS cover_any,
           max(CASE WHEN duration_min > 0 AND duration_min < 1200 THEN duration_min END)       AS duration_any,
           max(CASE WHEN languages IS NULL OR trim(languages)='' THEN NULL ELSE languages END) AS languages_any,
           max(CASE WHEN imdb_id IS NULL OR trim(imdb_id)='' THEN NULL ELSE imdb_id END)      AS imdb_any
    FROM ods.ods_movie
    WHERE subject_id IS NOT NULL AND trim(subject_id) <> ''
    GROUP BY subject_id
  ) a ON l.subject_id = a.subject_id
) x
WHERE x.rn = 1;

INSERT OVERWRITE TABLE dwd.dim_person
SELECT
  person_id,
  max(person_name)  AS person_name,
  count(1)          AS credit_cnt,
  '${dt}'           AS etl_date
FROM ods.ods_movie_credit
WHERE person_id IS NOT NULL AND trim(person_id) <> ''
GROUP BY person_id;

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
