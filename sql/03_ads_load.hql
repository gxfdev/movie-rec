SET hive.exec.dynamic.partition=true;
SET hive.exec.dynamic.partition.mode=nonstrict;

INSERT OVERWRITE TABLE ads.rec_result PARTITION (dt='${dt}')
SELECT user_id, subject_id, score, rank_no, reason, algo_ver
FROM ods.stg_rec_result WHERE dt = '${dt}';

INSERT OVERWRITE TABLE ads.rec_similar PARTITION (dt='${dt}')
SELECT subject_id, sim_subject_id, similarity, rank_no, algo
FROM ods.stg_rec_similar WHERE dt = '${dt}';

INSERT OVERWRITE TABLE ads.rec_hot PARTITION (dt='${dt}')
SELECT subject_id, bayes_score, rating_cnt, rank_no
FROM (
  SELECT subject_id, bayes_score, rating_cnt,
         row_number() OVER (ORDER BY bayes_score DESC) AS rank_no
  FROM dws.movie_stats
  WHERE rating_cnt >= 50
) t
WHERE rank_no <= 200;

INSERT OVERWRITE TABLE ads.eval_report
SELECT '${dt}', algo_ver, metric, metric_value, baseline_value, delta
FROM ods.stg_eval_report WHERE dt = '${dt}';

-- 豆瓣榜单名次：同一部片可能同时出现在多个榜里，按 (榜单, 影片) 取最新一次采集。
INSERT OVERWRITE TABLE ads.chart_movie PARTITION (dt='${dt}')
SELECT chart_key, chart_name, rank_no, subject_id, crawl_time
FROM (
  SELECT chart_key, chart_name, rank_no, subject_id, crawl_time,
         row_number() OVER (PARTITION BY chart_key, subject_id ORDER BY crawl_time DESC) AS rn
  FROM ods.ods_movie_chart
  WHERE dt = '${dt}'
    AND subject_id IS NOT NULL AND trim(subject_id) <> ''
) t
WHERE rn = 1;
