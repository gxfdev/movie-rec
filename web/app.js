/* MovieRec 前端：原生 SPA，无构建步骤。
 * 路由 / /discover /top /movie/:id /me /about
 */
(function () {
  'use strict';

  var app = document.getElementById('app');
  var modalRoot = document.getElementById('modal-root');
  var toastRoot = document.getElementById('toast-root');

  var KEY_TOKEN = 'mr.token';
  var KEY_USER = 'mr.uid';
  var KEY_NAME = 'mr.uname';
  var PAGE_SIZE = 24;

  var REASON_TEXT = {
    cf: '相似用户也在看',
    content: '同题材高分',
    hot: '近期热门',
    cold: '新用户推荐'
  };

  /* ---------------- 工具 ---------------- */

  function esc(value) {
    return String(value == null ? '' : value)
      .replace(/&/g, '&amp;')
      .replace(/</g, '&lt;')
      .replace(/>/g, '&gt;')
      .replace(/"/g, '&quot;');
  }

  function num(value) {
    var n = Number(value);
    return isFinite(n) && n > 0 ? n : 0;
  }

  function scoreText(value) {
    var n = num(value);
    return n ? n.toFixed(1) : '';
  }

  function countText(value) {
    var n = num(value);
    if (!n) return '';
    if (n >= 10000) return (n / 10000).toFixed(n >= 100000 ? 0 : 1) + ' 万人评价';
    return n + ' 人评价';
  }

  function compactCount(value) {
    var n = Number(value || 0);
    if (n >= 1e8) return (n / 1e8).toFixed(1) + ' 亿';
    if (n >= 1e4) return (n / 1e4).toFixed(1) + ' 万';
    return n.toLocaleString();
  }

  /* 「更新于」的相对时间：MySQL 的 datetime 没有时区后缀，按本地时间解析 */
  function relTime(text) {
    if (!text) return '';
    var ts = new Date(String(text).replace(' ', 'T')).getTime();
    if (!isFinite(ts)) return '';
    var minutes = Math.floor(Math.max(0, Date.now() - ts) / 60000);
    if (minutes < 1) return '刚刚同步';
    if (minutes < 60) return minutes + ' 分钟前同步';
    var hours = Math.floor(minutes / 60);
    if (hours < 24) return hours + ' 小时前同步';
    return Math.floor(hours / 24) + ' 天前同步';
  }

  function refreshUpdatedLabels() {
    document.querySelectorAll('[data-updated-time]').forEach(function (node) {
      var text = relTime(node.getAttribute('data-ts'));
      if (text) node.textContent = text;
    });
  }

  /* ---------------- 首页轮播 ---------------- */

  function carouselHtml(id, title, extra, items) {
    var cards = items.map(function (movie, index) {
      return cardHtml(movie, { rank: index + 1 });
    }).join('');
    return '<section class="sect">' +
      '<div class="sect-head"><h2>' + esc(title) +
      (extra ? '<small>' + esc(extra) + '</small>' : '') + '</h2>' +
      '<div class="car-nav">' +
      '<button class="car-btn" data-car-left="' + id + '" aria-label="上一页">‹</button>' +
      '<button class="car-btn" data-car-right="' + id + '" aria-label="下一页">›</button>' +
      '</div></div>' +
      '<div class="carousel" id="' + id + '">' + cards + '</div></section>';
  }

  function bindCarousels() {
    function slide(button, direction) {
      var target = document.getElementById(button.getAttribute(direction === 'left' ? 'data-car-left' : 'data-car-right'));
      if (!target) return;
      target.scrollBy({ left: direction === 'left' ? -target.clientWidth * 0.9 : target.clientWidth * 0.9, behavior: 'smooth' });
    }
    app.querySelectorAll('[data-car-left]').forEach(function (button) {
      button.addEventListener('click', function () { slide(button, 'left'); });
    });
    app.querySelectorAll('[data-car-right]').forEach(function (button) {
      button.addEventListener('click', function () { slide(button, 'right'); });
    });
  }

  function metaLine(movie) {
    var parts = [];
    if (movie.year) parts.push(movie.year);
    if (movie.countries && movie.countries.length) parts.push(movie.countries.slice(0, 2).join(' '));
    if (movie.duration_min) parts.push(movie.duration_min + ' 分钟');
    return parts.join(' · ');
  }

  function posterUrl(movie) {
    var id = movie && movie.subject_id;
    return id ? '/img/' + encodeURIComponent(id) : '/placeholder.svg';
  }

  function imgTag(movie, cls, lazy) {
    var initial = String((movie && movie.title) || '影').slice(0, 1);
    return '<span class="poster-fallback" aria-hidden="true">' + esc(initial) + '</span>' +
      '<img' + (cls ? ' class="' + cls + '"' : '') +
      ' src="' + esc(posterUrl(movie)) + '"' +
      ' alt="' + esc(movie.title || '') + '"' +
      (lazy === false ? '' : ' loading="lazy"') +
      ' onerror="this.style.visibility=\'hidden\'">';
  }

  /* ---------------- 登录态 ---------------- */

  function currentUser() {
    var id = localStorage.getItem(KEY_USER);
    return id ? { user_id: id, name: localStorage.getItem(KEY_NAME) || id } : null;
  }

  function saveAuth(data) {
    localStorage.setItem(KEY_TOKEN, data.token);
    localStorage.setItem(KEY_USER, data.user_id);
    localStorage.setItem(KEY_NAME, data.username || data.user_id);
    renderHeader();
  }

  function dropAuth() {
    localStorage.removeItem(KEY_TOKEN);
    localStorage.removeItem(KEY_USER);
    localStorage.removeItem(KEY_NAME);
    renderHeader();
  }

  /* ---------------- 请求 ---------------- */

  async function api(path, options) {
    options = options || {};
    var headers = { Accept: 'application/json' };
    if (options.body) headers['Content-Type'] = 'application/json';
    var token = localStorage.getItem(KEY_TOKEN);
    if (token && options.auth !== false) headers.Authorization = 'Bearer ' + token;

    var resp = await fetch('/api/v1' + path, {
      method: options.method || 'GET',
      headers: headers,
      body: options.body ? JSON.stringify(options.body) : undefined
    });

    var payload = null;
    try {
      payload = await resp.json();
    } catch (err) {
      throw new Error('服务返回了非 JSON 响应（HTTP ' + resp.status + '）');
    }
    if (!resp.ok || payload.code !== 0) {
      var failure = new Error(payload.message || 'HTTP ' + resp.status);
      failure.status = resp.status;
      throw failure;
    }
    return payload.data;
  }

  /* ---------------- 通用片段 ---------------- */

  function toast(message, type) {
    var node = document.createElement('div');
    node.className = 'toast' + (type === 'error' ? ' error' : '');
    node.textContent = message;
    toastRoot.appendChild(node);
    setTimeout(function () { node.remove(); }, 2800);
  }

  function skeletonGrid(count) {
    var cell = '<div class="sk-card"><div class="skeleton sk-thumb"></div>' +
      '<div class="skeleton sk-line"></div><div class="skeleton sk-line short"></div></div>';
    return '<div class="grid">' + new Array(count + 1).join(cell) + '</div>';
  }

  function cardHtml(movie, options) {
    options = options || {};
    var score = scoreText(movie.rating);
    // 卡片窄，年份 + 类型比「年份 · 地区 · 片长」更稳，不会被省略号切成半个分隔符
    var sub = [movie.year, (movie.genres || []).slice(0, 2).join(' ')]
      .filter(Boolean).join(' · ');
    var genres = (movie.genres || []).slice(0, 2).join(' ');
    return '<a class="card" href="/movie/' + encodeURIComponent(movie.subject_id) + '" data-link>' +
      '<div class="thumb">' + imgTag(movie) +
      (options.rank ? '<span class="rank-badge">' + options.rank + '</span>' : '') +
      (score ? '<span class="score-badge">' + score + '</span>' : '') +
      '</div>' +
      '<div class="card-title">' + esc(movie.title) + '</div>' +
      '<div class="card-sub">' + esc(sub || genres || '') + '</div>' +
      (options.reason && REASON_TEXT[options.reason]
        ? '<span class="card-flag">' + REASON_TEXT[options.reason] + '</span>' : '') +
      '</a>';
  }

  function gridHtml(items, options) {
    if (!items || !items.length) return emptyHtml('暂无影片', '换个筛选条件再试试');
    return '<div class="grid">' + items.map(function (movie, index) {
      return cardHtml(movie, options || {});
    }).join('') + '</div>';
  }

  function emptyHtml(title, hint) {
    return '<div class="empty"><h3>' + esc(title) + '</h3><p>' + esc(hint || '') + '</p></div>';
  }

  function sectionHtml(title, extra, moreHref, body) {
    return '<section class="sect">' +
      '<div class="sect-head"><h2>' + esc(title) +
      (extra ? '<small>' + esc(extra) + '</small>' : '') + '</h2>' +
      (moreHref ? '<a class="sect-more" href="' + esc(moreHref) + '" data-link>查看全部 →</a>' : '') +
      '</div>' + body + '</section>';
  }

  function pagerHtml(page, pages, buildHref) {
    if (pages <= 1) return '';
    var list = [];
    var start = Math.max(1, page - 2);
    var end = Math.min(pages, start + 4);
    start = Math.max(1, end - 4);

    list.push('<a class="page-btn' + (page <= 1 ? ' disabled' : '') + '" href="' +
      (page <= 1 ? '#' : buildHref(page - 1)) + '" data-link>上一页</a>');
    if (start > 1) {
      list.push('<a class="page-btn" href="' + buildHref(1) + '" data-link>1</a>');
      if (start > 2) list.push('<span class="page-gap">…</span>');
    }
    for (var i = start; i <= end; i++) {
      list.push('<a class="page-btn' + (i === page ? ' active' : '') + '" href="' + buildHref(i) + '" data-link>' + i + '</a>');
    }
    if (end < pages) {
      if (end < pages - 1) list.push('<span class="page-gap">…</span>');
      list.push('<a class="page-btn" href="' + buildHref(pages) + '" data-link>' + pages + '</a>');
    }
    list.push('<a class="page-btn' + (page >= pages ? ' disabled' : '') + '" href="' +
      (page >= pages ? '#' : buildHref(page + 1)) + '" data-link>下一页</a>');
    return '<div class="pagination">' + list.join('') + '</div>';
  }

  /* ---------------- 顶栏 / 登录 ---------------- */

  function renderHeader() {
    var box = document.getElementById('header-actions');
    var user = currentUser();
    if (user) {
      box.innerHTML = '<a class="user-chip" href="/me" data-link>' +
        '<span class="avatar">' + esc(user.name.slice(0, 1).toUpperCase()) + '</span>' +
        '<span>' + esc(user.name) + '</span></a>' +
        '<button class="btn btn-ghost btn-sm" id="logout">退出</button>';
      document.getElementById('logout').addEventListener('click', function () {
        dropAuth();
        toast('已退出');
        navigate('/');
      });
    } else {
      box.innerHTML = '<button class="btn btn-sm" id="guest">游客体验</button>' +
        '<button class="btn btn-sm btn-primary" id="login">登录</button>';
      document.getElementById('guest').addEventListener('click', guestLogin);
      document.getElementById('login').addEventListener('click', function () { openLogin(); });
    }

    document.querySelectorAll('[data-nav]').forEach(function (link) {
      link.classList.toggle('active', link.getAttribute('data-nav') === location.pathname);
    });
  }

  function closeModal() { modalRoot.innerHTML = ''; }

  function openLogin(mode) {
    var register = mode === 'register';
    modalRoot.innerHTML =
      '<div class="modal-backdrop"><div class="modal" role="dialog" aria-modal="true" aria-label="登录">' +
      '<button class="modal-close" aria-label="关闭">×</button>' +
      '<h2>' + (register ? '注册账号' : '登录') + '</h2>' +
      '<p class="hint">' + (register ? '注册后即可保存评分与片单' : '登录后获得属于你的推荐结果') + '</p>' +
      '<form id="auth-form" novalidate>' +
      '<div class="field"><label for="u">用户名</label>' +
      '<input id="u" name="username" autocomplete="username" required minlength="3" maxlength="32" placeholder="3-32 位中英文、数字或下划线"></div>' +
      '<div class="field"><label for="p">密码</label>' +
      '<input id="p" name="password" type="password" autocomplete="' + (register ? 'new-password' : 'current-password') + '" required minlength="6" placeholder="至少 6 位"></div>' +
      '<button class="btn btn-primary btn-block" type="submit">' + (register ? '注册并登录' : '登录') + '</button>' +
      '</form>' +
      '<div class="modal-divider">或</div>' +
      '<button class="btn btn-block" id="modal-guest">直接以游客身份进入</button>' +
      '<p class="modal-foot">' + (register
        ? '已有账号？<a href="#" id="switch">去登录</a>'
        : '还没有账号？<a href="#" id="switch">注册一个</a>') + '</p>' +
      '</div></div>';

    modalRoot.querySelector('.modal-backdrop').addEventListener('click', function (event) {
      if (event.target.classList.contains('modal-backdrop')) closeModal();
    });
    modalRoot.querySelector('.modal-close').addEventListener('click', closeModal);
    modalRoot.querySelector('#modal-guest').addEventListener('click', function () {
      closeModal();
      guestLogin();
    });
    modalRoot.querySelector('#switch').addEventListener('click', function (event) {
      event.preventDefault();
      openLogin(register ? 'login' : 'register');
    });
    modalRoot.querySelector('#auth-form').addEventListener('submit', async function (event) {
      event.preventDefault();
      var form = event.target;
      var button = form.querySelector('button[type=submit]');
      var username = form.username.value.trim();
      var password = form.password.value;
      // 先在本地把规则讲清楚，别让用户撞了 400 才知道哪里不对
      var problem = '';
      if (username.length < 3 || username.length > 32) {
        problem = '用户名长度 3-32 位';
      } else if (!/^[A-Za-z0-9_.\u4e00-\u9fa5-]+$/.test(username)) {
        problem = '用户名只能包含中英文、数字、下划线、短横线或点号';
      } else if (register && password.length < 6) {
        problem = '密码至少 6 位';
      } else if (!password) {
        problem = '请输入密码';
      }
      if (problem) {
        toast(problem, 'error');
        return;
      }
      button.disabled = true;
      try {
        var data = await api('/auth/' + (register ? 'register' : 'login'), {
          method: 'POST',
          auth: false,
          body: { username: username, password: password }
        });
        saveAuth(data);
        closeModal();
        toast(register ? '账号已创建' : '登录成功');
        render();
      } catch (error) {
        toast(error.message, 'error');
        button.disabled = false;
      }
    });
    modalRoot.querySelector('#u').focus();
  }

  async function guestLogin() {
    try {
      var data = await api('/auth/guest', { method: 'POST', auth: false });
      saveAuth(data);
      toast('已进入游客模式');
      render();
    } catch (error) {
      toast(error.message, 'error');
    }
  }

  /* ---------------- 首页 ---------------- */

  /* 豆瓣对未上映的新片会把简介字段写成「暂无简介」，这不是简介 */
  var EMPTY_INTRO = ['暂无简介', '暂无剧情简介', '暂无', ''];

  function hasIntro(text) {
    return !!text && EMPTY_INTRO.indexOf(String(text).trim()) === -1;
  }

  async function pageHome() {
    app.innerHTML = '<div style="padding:36px 0">' + skeletonGrid(6) + '</div>';

    var boot = await Promise.all([
      api('/chart?key=movie_real_time_hotest&size=11').catch(function () { return null; }),
      api('/chart?key=movie_weekly_best&size=10').catch(function () { return null; }),
      api('/hot?size=18').catch(function () { return null; }),
      api('/movies/search?sort=score&has_cover=1&size=12').catch(function () { return { items: [] }; }),
      api('/movies/search?sort=new&has_cover=1&size=12').catch(function () { return { items: [] }; }),
      api('/stats').catch(function () { return null; })
    ]);
    var realtime = boot[0] && (boot[0].items || []).length ? boot[0] : null;
    var weekly = boot[1] && (boot[1].items || []).length ? boot[1] : null;
    var hot = (boot[2] && boot[2].items) || [];
    var highRated = (boot[3] && boot[3].items) || [];
    var fresh = (boot[4] && boot[4].items) || [];
    var stats = boot[5] || {};

    // 榜首来自豆瓣实时热门榜，随豆瓣榜单滚动更新；接口没数据时退回热度榜
    var ranked = realtime ? realtime.items : hot;
    if (!ranked.length) {
      app.innerHTML = emptyHtml('片库还没有数据', '请先运行采集、ETL 与推荐任务');
      return;
    }

    var user = currentUser();
    var rec = null;
    if (user) {
      try {
        rec = await api('/recommend?user_id=' + encodeURIComponent(user.user_id) + '&size=12');
      } catch (error) {
        rec = null;
      }
    }

    // 榜首优先；新片常常还没采到简介，这时在前三名里找一部有简介的做主推，角标写真实名次
    var featured = null;
    for (var i = 0; i < Math.min(3, ranked.length) && !featured; i++) {
      var candidate = ranked[i];
      var detail = await api('/movies/' + encodeURIComponent(candidate.subject_id))
        .catch(function () { return null; });
      var merged = Object.assign({}, candidate, detail || {});
      if (hasIntro(merged.intro) || i === ranked.length - 1) featured = merged;
    }
    if (!featured) featured = ranked[0];

    var sideList = ranked.slice(1, 8).map(function (movie) {
      return '<a class="rank-row" href="/movie/' + encodeURIComponent(movie.subject_id) + '" data-link>' +
        '<span class="rank-no">' + (movie.rank || 0) + '</span>' +
        '<span class="rank-thumb">' + imgTag(movie) + '</span>' +
        '<span class="rank-info"><span class="rank-title">' + esc(movie.title) + '</span>' +
        '<span class="rank-sub">' + [movie.year,
          scoreText(movie.rating) ? scoreText(movie.rating) + ' 分' : ''].filter(Boolean).join(' · ') +
        '</span></span></a>';
    }).join('');

    var chartName = realtime ? realtime.chart_name || '实时热门' : '热门排行';

    var html =
      '<div class="dayline">' +
      '<span class="dayline-tag">实时更新</span>' +
      '<p>榜单同步自豆瓣实时热榜，片库 <b>' + Number(stats.movies || 0).toLocaleString() + '</b> 部，' +
      '累计 <b>' + compactCount(stats.douban_ratings) + '</b>人评价</p>' +
      (stats.updated_at
        ? '<span class="dayline-time" data-updated-time data-ts="' + esc(String(stats.updated_at)) + '">刚刚同步</span>' : '') +
      '</div>' +

      '<section class="hero">' +
      '<a class="hero-poster" href="/movie/' + encodeURIComponent(featured.subject_id) + '" data-link>' +
      imgTag(featured, '', false) +
      '<span class="hero-badge">' + esc(chartName) + ' No.' + (featured.rank || 1) + '</span></a>' +
      '<div class="hero-body">' +
      '<span class="eyebrow">' + esc(chartName) + '</span>' +
      '<h1 class="hero-title">' + esc(featured.title) + '</h1>' +
      '<div class="hero-meta">' +
      [featured.year, (featured.countries || []).slice(0, 2).join(' '),
        (featured.genres || []).slice(0, 3).join(' / '),
        featured.duration_min ? featured.duration_min + ' 分钟' : ''].filter(Boolean)
        .map(function (text) { return '<span>' + esc(text) + '</span>'; }).join('<span class="dot"></span>') +
      '</div>' +
      (scoreText(featured.rating)
        ? '<div class="hero-score"><strong>' + scoreText(featured.rating) + '</strong>' +
          '<span>' + esc(countText(featured.rating_count) || '豆瓣评分') + '</span></div>' : '') +
      (hasIntro(featured.intro) ? '<p class="hero-intro">' + esc(featured.intro.slice(0, 170)) + '</p>' : '') +
      '<div class="hero-actions">' +
      '<a class="btn btn-primary" href="/movie/' + encodeURIComponent(featured.subject_id) + '" data-link>查看详情</a>' +
      '<a class="btn" href="/top" data-link>完整榜单</a>' +
      '</div></div>' +
      '<aside class="hero-side"><div class="side-head">' + esc(chartName) + ' · 实时排名</div>' +
      sideList + '</aside>' +
      '</section>';

    if (ranked.length > 6) {
      html += carouselHtml('hot-carousel', '热门影片', '豆瓣实时热门 · 左右翻页浏览', ranked.slice(0, 14));
    }

    if (weekly) {
      html += sectionHtml(weekly.chart_name || '一周口碑榜', '豆瓣本周口碑，按名次排列', '/top',
        '<div class="grid">' + weekly.items.map(function (movie) {
          return cardHtml(movie, { rank: movie.rank });
        }).join('') + '</div>');
    }

    if (user && rec && rec.items && rec.items.length) {
      html += sectionHtml('为你推荐',
        rec.algo_version ? '算法版本 ' + rec.algo_version : '',
        '/discover',
        gridHtml(rec.items.slice(0, 12), { reason: true }));
    }

    html += sectionHtml('豆瓣高分', '按评分与评价人数加权排序', '/top?sort=score',
      gridHtml(highRated.length ? highRated : ranked.slice(0, 12)));

    html += sectionHtml('最新上映', '按上映年份排序', '/top?sort=new',
      '<div class="row-scroll">' + (fresh.length ? fresh : ranked).slice(0, 14).map(function (movie) {
        return cardHtml(movie);
      }).join('') + '</div>');

    app.innerHTML = html;
    bindCarousels();
    loadGenres();
  }

  async function loadGenres() {
    try {
      var data = await api('/genres?limit=12');
      var items = data.items || [];
      if (!items.length) return;
      var html = '<section class="sect"><div class="sect-head"><h2>按类型浏览</h2></div>' +
        '<div class="chips">' + items.map(function (item) {
          return '<a class="chip" href="/discover?genre=' + encodeURIComponent(item.name) + '" data-link>' +
            esc(item.name) + '<em>' + item.count + '</em></a>';
        }).join('') + '</div></section>';
      app.insertAdjacentHTML('beforeend', html);
    } catch (error) {
      /* 类型分布失败不影响主内容 */
    }
  }

  /* ---------------- 发现 ---------------- */

  function readQuery() {
    return new URLSearchParams(location.search);
  }

  async function pageDiscover() {
    var params = readQuery();
    var state = {
      q: params.get('q') || '',
      genre: params.get('genre') || '',
      sort: params.get('sort') || 'score',
      year: params.get('year') || '',
      page: Math.max(1, parseInt(params.get('page') || '1', 10) || 1)
    };

    var sorts = [['score', '综合排序'], ['hot', '评价最多'], ['new', '最新上映'], ['rating', '高分优先']];
    var years = [['', '全部'], ['2025', '2025'], ['2024', '2024'], ['2023', '2023'],
      ['2020', '2020 以后'], ['2010', '2010 以后'], ['2000', '2000 以后'], ['1990', '90 年代']];

    var genreItems = [];
    try {
      genreItems = (await api('/genres?limit=18')).items || [];
    } catch (error) {
      genreItems = [];
    }

    var genreTabs = '<button class="tab' + (state.genre ? '' : ' active') + '" data-genre="">全部</button>' +
      genreItems.map(function (item) {
        return '<button class="tab' + (state.genre === item.name ? ' active' : '') +
          '" data-genre="' + esc(item.name) + '">' + esc(item.name) + '</button>';
      }).join('');

    var sortTabs = sorts.map(function (pair) {
      return '<button class="tab' + (state.sort === pair[0] ? ' active' : '') +
        '" data-sort="' + pair[0] + '">' + pair[1] + '</button>';
    }).join('');

    var yearTabs = years.map(function (pair) {
      return '<button class="tab' + (state.year === pair[0] ? ' active' : '') +
        '" data-year="' + pair[0] + '">' + pair[1] + '</button>';
    }).join('');

    app.innerHTML =
      '<div class="filters">' +
      (state.q ? '<div class="filter-line"><span class="filter-label">关键词</span>' +
        '<div class="filter-items"><span class="chip active">' + esc(state.q) +
        '<em data-clear-q style="cursor:pointer">×</em></span></div></div>' : '') +
      '<div class="filter-line"><span class="filter-label">类型</span><div class="filter-items">' + genreTabs + '</div></div>' +
      '<div class="filter-line"><span class="filter-label">年代</span><div class="filter-items">' + yearTabs + '</div></div>' +
      '<div class="filter-line"><span class="filter-label">排序</span><div class="filter-items">' + sortTabs + '</div></div>' +
      '</div><div id="result">' + skeletonGrid(12) + '</div>';

    function buildHref(next) {
      var merged = Object.assign({}, state, next);
      var query = new URLSearchParams();
      if (merged.q) query.set('q', merged.q);
      if (merged.genre) query.set('genre', merged.genre);
      if (merged.sort && merged.sort !== 'score') query.set('sort', merged.sort);
      if (merged.year) query.set('year', merged.year);
      if (merged.page && merged.page > 1) query.set('page', String(merged.page));
      var text = query.toString();
      return '/discover' + (text ? '?' + text : '');
    }

    function go(next) {
      history.pushState({}, '', buildHref(Object.assign({ page: 1 }, next)));
      render();
    }

    app.querySelectorAll('[data-genre]').forEach(function (button) {
      button.addEventListener('click', function () { go({ genre: button.getAttribute('data-genre') }); });
    });
    app.querySelectorAll('[data-sort]').forEach(function (button) {
      button.addEventListener('click', function () { go({ sort: button.getAttribute('data-sort') }); });
    });
    app.querySelectorAll('[data-year]').forEach(function (button) {
      button.addEventListener('click', function () { go({ year: button.getAttribute('data-year') }); });
    });
    var clear = app.querySelector('[data-clear-q]');
    if (clear) clear.addEventListener('click', function () { go({ q: '' }); });

    var target = '/movies/search?size=' + PAGE_SIZE + '&page=' + state.page + '&sort=' + state.sort;
    if (state.q) target += '&q=' + encodeURIComponent(state.q);
    if (state.genre) target += '&genre=' + encodeURIComponent(state.genre);
    if (state.year) {
      var from = Number(state.year);
      if (state.year === '2020' || state.year === '2010' || state.year === '2000') {
        target += '&year_from=' + from;
      } else if (state.year === '1990') {
        target += '&year_from=1990&year_to=1999';
      } else {
        target += '&year_from=' + from + '&year_to=' + from;
      }
    }

    var box = document.getElementById('result');
    try {
      var data = await api(target);
      var head = '<div class="sect-head" style="margin:20px 0 16px">' +
        '<h2 style="font-size:15px;font-weight:500;color:var(--ink-3)">共 ' + (data.total || 0) + ' 部影片</h2></div>';
      box.innerHTML = head + gridHtml(data.items) +
        pagerHtml(data.page, data.pages, function (page) { return buildHref({ page: page }); });
    } catch (error) {
      box.innerHTML = emptyHtml('搜索失败', error.message);
    }
  }

  /* ---------------- 榜单 ---------------- */

  async function pageTop() {
    var params = readQuery();
    var sort = params.get('sort') || 'score';
    var page = Math.max(1, parseInt(params.get('page') || '1', 10) || 1);
    var tabs = [['score', '豆瓣高分'], ['hot', '评价最多'], ['new', '最新上映']];

    var html = '<div class="sect-head" style="padding-top:28px"><h2>榜单' +
      '<small>全站影片排序，数据每日更新</small></h2></div>' +
      '<div class="filter-line"><span class="filter-label">榜单</span><div class="filter-items">' +
      tabs.map(function (pair) {
        return '<button class="tab' + (sort === pair[0] ? ' active' : '') + '" data-sort="' + pair[0] + '">' +
          pair[1] + '</button>';
      }).join('') + '</div></div><div id="result">' + skeletonGrid(12) + '</div>';
    app.innerHTML = html;

    app.querySelectorAll('[data-sort]').forEach(function (button) {
      button.addEventListener('click', function () {
        var next = '/top' + (button.getAttribute('data-sort') === 'score' ? '' : '?sort=' + button.getAttribute('data-sort'));
        navigate(next);
      });
    });

    var box = document.getElementById('result');
    try {
      var data = await api('/movies/search?size=' + PAGE_SIZE + '&page=' + page + '&sort=' + sort);
      var items = (data.items || []).map(function (movie, index) {
        movie._rank = (page - 1) * PAGE_SIZE + index + 1;
        return movie;
      });
      var body = '<div class="grid">' + items.map(function (movie) {
        return cardHtml(movie, { rank: movie._rank });
      }).join('') + '</div>';
      box.innerHTML = body + pagerHtml(data.page, data.pages, function (next) {
        return '/top?' + new URLSearchParams(Object.assign(
          { sort: sort }, next > 1 ? { page: String(next) } : {})).toString();
      });
    } catch (error) {
      box.innerHTML = emptyHtml('榜单加载失败', error.message);
    }
  }

  /* ---------------- 详情 ---------------- */

  async function pageDetail(subjectId) {
    app.innerHTML = '<div style="padding:36px 0">' + skeletonGrid(6) + '</div>';
    var movie;
    try {
      movie = await api('/movies/' + encodeURIComponent(subjectId));
    } catch (error) {
      app.innerHTML = emptyHtml('影片不存在', error.message);
      return;
    }

    var facts = [
      ['导演', (movie.directors || []).join(' / ')],
      ['主演', (movie.actors || []).slice(0, 6).join(' / ')],
      ['类型', (movie.genres || []).join(' / ')],
      ['地区', (movie.countries || []).join(' / ')],
      ['语言', (movie.languages || []).join(' / ')],
      ['上映', movie.year || '']
    ].filter(function (row) { return row[1]; }).map(function (row) {
      return '<div class="fact"><dt>' + row[0] + '</dt><dd>' + esc(row[1]) + '</dd></div>';
    }).join('');

    var similar = movie.similar || [];

    app.innerHTML =
      '<div class="detail">' +
      '<a class="detail-back" href="/" data-link>← 返回</a>' +
      '<div class="detail-head">' +
      '<div><div class="detail-poster">' + imgTag(movie, '', false) + '</div></div>' +
      '<div>' +
      '<h1 class="detail-title">' + esc(movie.title) + '</h1>' +
      '<div class="detail-alias">' + esc(movie.original_title || '') +
      (movie.original_title && movie.year ? ' · ' + movie.year : '') + '</div>' +
      '<div class="detail-score">' +
      '<div class="big-score">' + (scoreText(movie.rating)
        ? '<b>' + scoreText(movie.rating) + '</b><span>/ 10</span>' : '<b style="color:var(--ink-3);font-size:18px">暂无评分</b>') +
      '</div>' +
      '<div class="score-meta">' + esc(countText(movie.rating_count) || '豆瓣评分') +
      (movie.duration_min ? '<br>' + movie.duration_min + ' 分钟' : '') + '</div>' +
      '<div class="my-score">' +
      '<div class="my-score-label">我的评分</div>' +
      '<div class="stars" id="stars">' + [1, 2, 3, 4, 5].map(function (n) {
        return '<button class="star" data-value="' + n + '" title="' + n + ' 星">★</button>';
      }).join('') + '</div></div>' +
      '</div>' +
      '<dl class="facts">' + facts + '</dl>' +
      '<div class="detail-actions">' +
      '<button class="btn btn-primary" id="btn-watch">标记看过</button>' +
      '<button class="btn" id="btn-fav">加入片单</button>' +
      '<a class="btn btn-ghost" href="' + esc(movie.detail_url || '#') + '" target="_blank" rel="noopener">豆瓣页面 ↗</a>' +
      '</div></div></div>' +

      (hasIntro(movie.intro)
        ? '<section class="block"><h2>剧情简介</h2><p class="prose">' + esc(movie.intro) + '</p></section>'
        : '') +

      ((movie.reviews || []).length
        ? '<section class="block"><h2>短评</h2><ul class="reviews">' +
          movie.reviews.map(function (item) {
            var meta = [];
            if (item.useful_count) meta.push(item.useful_count + ' 人觉得有用');
            if (item.date) meta.push(item.date);
            return '<li><p>' + esc(item.excerpt) + '</p>' +
              (meta.length ? '<span>' + esc(meta.join(' · ')) + '</span>' : '') + '</li>';
          }).join('') + '</ul></section>'
        : '') +

      (similar.length ? '<section class="block"><h2>相似影片</h2>' + gridHtml(similar) + '</section>' : '') +
      '</div>';

    var user = currentUser();

    function send(action, value) {
      if (!user) {
        toast('请先登录或使用游客体验', 'error');
        openLogin();
        return;
      }
      api('/feedback', {
        method: 'POST',
        body: { user_id: user.user_id, subject_id: subjectId, action: action, value: value || 1 }
      }).then(function () {
        var text = action === 'rate' ? '已记录评分' : action === 'favorite' ? '已加入片单' : '已标记看过';
        toast(text);
      }).catch(function (error) {
        toast(error.message, 'error');
      });
    }

    document.getElementById('btn-watch').addEventListener('click', function () { send('click', 1); });
    document.getElementById('btn-fav').addEventListener('click', function () {
      send('favorite', 1);
      this.textContent = '已在片单';
    });
    document.querySelectorAll('.star').forEach(function (button) {
      button.addEventListener('click', function () {
        var value = Number(button.getAttribute('data-value'));
        document.querySelectorAll('.star').forEach(function (star) {
          star.classList.toggle('on', Number(star.getAttribute('data-value')) <= value);
        });
        send('rate', value);
      });
    });
  }

  /* ---------------- 我的 ---------------- */

  async function pageMe() {
    var user = currentUser();
    if (!user) {
      app.innerHTML = emptyHtml('还没有登录', '登录后可以查看评分与片单');
      openLogin();
      return;
    }

    app.innerHTML = '<div class="sect"><div class="sect-head"><h2>我的记录' +
      '<small>' + esc(user.name) + '</small></h2>' +
      '<button class="btn btn-sm btn-ghost" id="refresh">刷新推荐</button></div>' +
      '<div id="mine">' + skeletonGrid(6) + '</div></div>';

    document.getElementById('refresh').addEventListener('click', function () {
      toast('推荐会在每日离线任务后更新');
    });

    var box = document.getElementById('mine');
    try {
      var data = await api('/me/behaviors?limit=60');
      var items = data.items || [];
      if (!items.length) {
        box.innerHTML = emptyHtml('还没有任何记录', '在影片详情页评分或加入片单后会出现在这里');
        return;
      }
      var labels = { rate: '评分', favorite: '片单', click: '看过' };
      box.innerHTML = '<div class="grid">' + items.map(function (item) {
        return cardHtml(item, {});
      }).join('') + '</div>';
      box.insertAdjacentHTML('afterbegin',
        '<p style="margin:0 0 16px;color:var(--ink-3);font-size:13px">共 ' + items.length +
        ' 条记录 · ' + items.map(function (item) { return labels[item.action] || ''; })
          .filter(function (v, i, a) { return v && a.indexOf(v) === i; }).join(' / ') + '</p>');
    } catch (error) {
      box.innerHTML = emptyHtml('加载失败', error.message);
    }
  }

  /* ---------------- 路由 ---------------- */

  function navigate(path) {
    if (location.pathname + location.search !== path) history.pushState({}, '', path);
    window.scrollTo(0, 0);
    render();
  }

  function render() {
    renderHeader();
    var path = location.pathname;
    var match = path.match(/^\/movie\/([^/]+)$/);
    if (path === '/') return pageHome();
    if (path === '/discover') return pageDiscover();
    if (path === '/top') return pageTop();
    if (path === '/me') return pageMe();
    if (match) return pageDetail(decodeURIComponent(match[1]));
    app.innerHTML = emptyHtml('页面不存在', '检查一下地址是否正确');
  }

  document.addEventListener('click', function (event) {
    var link = event.target.closest('[data-link]');
    if (!link) return;
    if (event.metaKey || event.ctrlKey || event.shiftKey || event.button !== 0) return;
    var href = link.getAttribute('href');
    if (!href || href.charAt(0) !== '/') return;
    event.preventDefault();
    closeModal();
    navigate(href);
  });

  document.getElementById('global-search').addEventListener('submit', function (event) {
    event.preventDefault();
    var value = event.target.elements.q.value.trim();
    navigate('/discover' + (value ? '?q=' + encodeURIComponent(value) : ''));
  });

  window.addEventListener('popstate', render);

  var query = readQuery().get('q');
  if (query && document.querySelector('.global-search input')) {
    document.querySelector('.global-search input').value = query;
  }

  var docsLink = document.querySelector('[data-docs]');
  if (docsLink) {
    docsLink.href = location.protocol + '//' + location.hostname + ':8000/docs';
  }

  /* 底部统计 + 「更新于」实时显示：每分钟拉一次 /stats，相对时间每 30 秒自转 */
  var latestStats = null;

  function paintStats() {
    if (latestStats) {
      var node = document.querySelector('[data-stats]');
      if (node) {
        var parts = ['片库 ' + Number(latestStats.movies || 0).toLocaleString() + ' 部',
          '豆瓣评价 ' + compactCount(latestStats.douban_ratings) + ' 条'];
        if (latestStats.updated_at) parts.push(relTime(latestStats.updated_at));
        node.textContent = parts.join(' · ');
      }
    }
    refreshUpdatedLabels();
  }

  function pollStats() {
    api('/stats').then(function (data) {
      latestStats = data;
      paintStats();
    }).catch(function () { /* 统计失败不影响页面 */ });
  }

  pollStats();
  setInterval(paintStats, 30000);
  setInterval(pollStats, 60000);

  render();
})();
