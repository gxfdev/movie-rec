from crawler.parser import (
    is_captcha_page,
    parse_comments,
    parse_list_page,
    parse_subject,
    subject_id_from_url,
)

SUBJECT_HTML = """
<html><body>
<span property="v:itemreviewed">测试电影 Test Movie</span>
<span class="year">(2020)</span>
<span property="v:initialReleaseDate" content="2020-01-01">2020-01-01</span>
<div id="info">
  <span class="pl">导演</span>: <a rel="v:directedBy" href="/celebrity/100">张三</a><br/>
  <span class="pl">编剧</span>: <a href="/celebrity/101">李四</a><br/>
  <span class="pl">主演</span>: <a rel="v:starring" href="/celebrity/102">王五</a> /
  <a rel="v:starring" href="/celebrity/103">赵六</a><br/>
  <span class="pl">类型:</span> <span property="v:genre">剧情</span> /
  <span property="v:genre">犯罪</span><br/>
  <span class="pl">制片国家/地区:</span> 中国大陆<br/>
  <span class="pl">语言:</span> 汉语普通话<br/>
  <span class="pl">片长:</span> <span property="v:runtime" content="120">120分钟</span><br/>
  <span class="pl">IMDb:</span> tt1234567
</div>
<strong class="rating_num" property="v:average">9.2</strong>
<span property="v:votes">123456</span>
<div id="mainpic"><img src="https://example.com/p.jpg"/></div>
<span property="v:summary"> 这是一段测试简介。 </span>
<div class="ratings-on-weight"><div class="item"><span>5星</span><span>44.6%</span></div></div>
</body></html>
"""

COMMENTS_HTML = """
<div class="comment-item">
  <div class="comment-info">
    <a href="https://movie.douban.com/people/user1/">用户1</a>
    <span class="rating allstar50" title="力荐"></span>
    <span class="comment-time" title="2020-01-01 12:00:00">2020-01-01</span>
  </div>
  <span class="short">不错，值得一看。联系 13800138000</span>
  <span class="votes vote-count">123</span>
</div>
"""


def test_subject_id_from_url():
    assert subject_id_from_url("https://movie.douban.com/subject/1292052/") == "1292052"


def test_parse_subject():
    movie, credits = parse_subject(
        SUBJECT_HTML, "https://movie.douban.com/subject/1292052/", "2026-11-28 10:00:00"
    )
    assert movie["subject_id"] == "1292052"
    assert movie["title"] == "测试电影 Test Movie"
    assert movie["release_year"] == 2020
    assert movie["genres"] == "剧情|犯罪"
    assert movie["countries"] == "中国大陆"
    assert movie["languages"] == "汉语普通话"
    assert movie["duration_min"] == 120
    assert movie["douban_score"] == 9.2
    assert movie["score_count"] == 123456
    assert movie["imdb_id"] == "tt1234567"
    assert "测试简介" in movie["intro"]
    assert movie["star_dist"].startswith("5:")
    assert len(credits) >= 4
    assert {credit["credit_type"] for credit in credits} >= {"director", "writer", "actor"}


def test_parse_comments_masks_personal_info():
    rows = parse_comments(COMMENTS_HTML, "1292052", "2026-11-28 10:00:00")
    assert len(rows) == 1
    assert rows[0]["rating"] == 5
    assert rows[0]["useful_count"] == 123
    assert rows[0]["user_hash"] and "user1" not in rows[0]["user_hash"]
    assert "13800138000" not in rows[0]["comment_digest"]


def test_list_and_captcha():
    ids = parse_list_page('<a href="/subject/1/">1</a><a href="/subject/2/">2</a>')
    assert ids == ["1", "2"]
    assert is_captcha_page("<html>请输入验证码</html>")
    assert not is_captcha_page(SUBJECT_HTML)
