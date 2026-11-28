/* MovieRec 前端：无构建步骤的原生 SPA */
(function () {
  'use strict';

  var app = document.getElementById('app');
  var modalRoot = document.getElementById('modal-root');
  var toastRoot = document.getElementById('toast-root');
  var TOKEN_KEY = 'movierec_token';
  var USER_KEY = 'movierec_user';
  var NAME_KEY = 'movierec_username';

  var GENRES = ['剧情', '喜剧', '动作', '爱情', '科幻', '悬疑', '犯罪', '动画', '奇幻', '惊悚', '冒险', '家庭'];

  function escapeHtml(value) {
    return String(value == null ? '' : value)
      .replace(/&/g, '&amp;').replace(/</g, '&lt;').replace(/>/g, '&gt;')
      .replace(/"/g, '&quot;').replace(/'/g, '&#39;');
  }

  function escapeXml(value) {
    return escapeHtml(value);
  }

  function hashCode(text) {
    var hash = 5381;
    for (var i = 0; i < text.length; i++) hash = ((hash << 5) + hash + text.charCodeAt(i)) | 0;
    return Math.abs(hash);
  }

  function svgPoster(movie) {
    var seed = hashCode(movie.subject_id || movie.title || 'movie');
    var hue = seed % 360;
    var hue2 = (hue + 40 + seed % 60) % 360;
    var title = String(movie.title || '电影').slice(0, 9);
    var year = movie.year ? String(movie.year) : '';
    var svg = '<svg xmlns="http://www.w3.org/2000/svg" width="360" height="540" viewBox="0 0 360 540">' +
      '<defs><linearGradient id="g" x1="0" y1="0" x2="1" y2="1">' +
      '<stop offset="0" stop-color="hsl(' + hue + ',48%,26%)"/>' +
      '<stop offset="1" stop-color="hsl(' + hue2 + ',55%,12%)"/>' +
      '</linearGradient></defs>' +
      '<rect width="360" height="540" fill="url(#g)"/>' +
      '<circle cx="300" cy="90" r="120" fill="rgba(255,255,255,0.045)"/>' +
      '<circle cx="50" cy="470" r="150" fill="rgba(0,0,0,0.12)"/>' +
      '<text x="28" y="72" fill="rgba(255,255,255,0.45)" font-size="15" font-family="sans-serif" letter-spacing="4">MOVIEREC</text>' +
      '<text x="28" y="430" fill="#ffffff" font-size="34" font-weight="700" font-family="sans-serif">' + escapeXml(title) + '</text>' +
      '<text x="28" y="470" fill="rgba(255,255,255,0.65)" font-size="17" font-family="sans-serif">' + escapeXml(year) + '</text>' +
      '</svg>';
    return 'data:image/svg+xml;charset=utf-8,' + encodeURIComponent(svg);
  }

  function poster(movie) {
    var url = movie && movie.cover_url;
    if (url && /^(https?:\/\/|\/)/.test(url)) return url;
    return svgPoster(movie || {});
  }

  function posterTag(movie, extraClass) {
    return '<img class="' + (extraClass || '') + '" src="' + escapeHtml(poster(movie)) +
      '" alt="' + escapeHtml(movie.title || '海报') + '" loading="lazy" ' +
      'onerror="this.onerror=null;this.src=\'' + svgPoster({ subject_id: movie.subject_id, title: movie.title, year: movie.year }) + '\'" />';
  }

  function reasonText(reason) {
    return ({ cf: '协同过滤', content: '内容相似', hot: '热门', cold: '冷启动推荐' })[reason] || '推荐';
  }

  function ratingText(value) {
    var number = Number(value);
    if (!number || !isFinite(number)) return '—';
    return number.toFixed(1);
  }

  function cardHtml(item, index) {
    var movie = item;
    var rank = item.rank || (index + 1);
    var tags = (item.genres || []).slice(0, 2).map(function (g) {
      return '<span class="tag">' + escapeHtml(g) + '</span>';
    }).join('');
    var score = item.rating != null ? ratingText(item.rating) : (item.score != null ? (item.score * 10).toFixed(1) : '—');
    return '<a class="card" href="/movie/' + encodeURIComponent(item.subject_id) + '" data-link>' +
      '<div class="poster">' + posterTag(item) +
      '<span class="rank">' + rank + '</span><span class="score">★ ' + score + '</span></div>' +
      '<div class="card-body"><div class="card-title">' + escapeHtml(item.title || '未知影片') + '</div>' +
      '<div class="card-sub">' + escapeHtml(item.year || '') + ' · ' + escapeHtml((item.countries || []).join(' / ')) + '</div>' +
      '<div class="card-tags">' + tags + '</div>' +
      (item.reason ? '<span class="reason">' + escapeHtml(reasonText(item.reason)) + '</span>' : '') +
      '</div></a>';
  }

  function gridHtml(items) {
    if (!items || !items.length) return '<div class="empty">暂无数据，请先运行采集/ETL/推荐任务。</div>';
    return '<div class="grid">' + items.map(cardHtml).join('') + '</div>';
  }

  function loading() {
    app.innerHTML = '<div class="loading"><div class="spinner"></div><p>正在加载…</p></div>';
  }

  function errorBox(message) {
    app.innerHTML = '<div class="error-box"><h2>加载失败</h2><p>' + escapeHtml(message) + '</p>' +
      '<p><code>请检查 API 服务与网络连通性</code></p></div>';
  }

  function toast(message, type) {
    var node = document.createElement('div');
    node.className = 'toast' + (type === 'error' ? ' error' : '');
    node.textContent = message;
    toastRoot.appendChild(node);
    setTimeout(function () { node.remove(); }, 3200);
  }

  async function api(path, options) {
    options = options || {};
    var headers = { 'Accept': 'application/json' };
    if (options.body) headers['Content-Type'] = 'application/json';
    var token = localStorage.getItem(TOKEN_KEY);
    if (token && options.auth !== false) headers['Authorization'] = 'Bearer ' + token;
    var response = await fetch('/api/v1' + path, {
      method: options.method || 'GET',
      headers: headers,
      body: options.body ? JSON.stringify(options.body) : undefined
    });
    var payload;
    try { payload = await response.json(); }
    catch (e) { throw new Error('服务返回了非 JSON 响应（HTTP ' + response.status + '）'); }
    if (!response.ok || payload.code !== 0) {
      var error = new Error(payload.message || ('HTTP ' + response.status));
      error.code = payload.code;
      error.status = response.status;
      throw error;
    }
    return payload.data;
  }

  function currentUser() {
    var id = localStorage.getItem(USER_KEY);
    return id ? { user_id: id, username: localStorage.getItem(NAME_KEY) || id } : null;
  }

  function setAuth(data) {
    localStorage.setItem(TOKEN_KEY, data.token);
    localStorage.setItem(USER_KEY, data.user_id);
    localStorage.setItem(NAME_KEY, data.username || data.user_id);
    renderHeader();
  }

  function clearAuth() {
    [TOKEN_KEY, USER_KEY, NAME_KEY].forEach(function (key) { localStorage.removeItem(key); });
    renderHeader();
  }

  function renderHeader() {
    var actions = document.getElementById('header-actions');
    var user = currentUser();
    if (user) {
      actions.innerHTML = '<div class="user-chip"><span class="avatar">' +
        escapeHtml(user.username.slice(0, 1).toUpperCase()) + '</span>' +
        '<span>' + escapeHtml(user.username) + '</span>' +
        '<button class="btn btn-sm btn-ghost" id="logout-btn">退出</button></div>';
      document.getElementById('logout-btn').addEventListener('click', function () {
        clearAuth(); toast('已退出登录'); navigate('/');
      });
    } else {
      actions.innerHTML = '<button class="btn btn-sm" id="guest-btn">游客体验</button>' +
        '<button class="btn btn-sm btn-primary" id="login-btn">登录</button>';
      document.getElementById('guest-btn').addEventListener('click', guestLogin);
      document.getElementById('login-btn').addEventListener('click', openLogin);
    }
    var links = document.querySelectorAll('.nav a');
    links.forEach(function (link) {
      link.classList.toggle('active', link.getAttribute('href') === location.pathname);
    });
  }

  function navigate(path) {
    if (location.pathname + location.search !== path) history.pushState({}, '', path);
    window.scrollTo({ top: 0, behavior: 'instant' });
    render();
  }

  function closeModal() { modalRoot.innerHTML = ''; }

  function openLogin(tab) {
    var isRegister = tab === 'register';
    modalRoot.innerHTML =
      '<div class="modal-backdrop"><div class="modal" role="dialog" aria-modal="true">' +
      '<button class="modal-close" aria-label="关闭">×</button>' +
      '<h2>' + (isRegister ? '注册账号' : '欢迎回来') + '</h2>' +
      '<p class="hint">登录后获得个性化推荐，并可收藏、评分电影</p>' +
      '<form id="auth-form">' +
      '<div class="field"><label>用户名</label><input name="username" required minlength="3" maxlength="32" autocomplete="username" /></div>' +
      '<div class="field"><label>密码</label><input name="password" type="password" required minlength="6" maxlength="64" autocomplete="current-password" /></div>' +
      '<button class="btn btn-primary" type="submit">' + (isRegister ? '注册并登录' : '登录') + '</button>' +
      '</form>' +
      '<div class="modal-divider">或</div>' +
      '<button class="btn" id="modal-guest">使用游客账号快速体验</button>' +
      '<p class="hint" style="margin-top:14px">' +
      (isRegister ? '已有账号？<a href="#" id="switch-auth" style="color:var(--gold)">去登录</a>'
        : '还没有账号？<a href="#" id="switch-auth" style="color:var(--gold)">立即注册</a>') +
      '</p></div></div>';

    modalRoot.querySelector('.modal-backdrop').addEventListener('click', function (event) {
      if (event.target.classList.contains('modal-backdrop')) closeModal();
    });
    modalRoot.querySelector('.modal-close').addEventListener('click', closeModal);
    modalRoot.querySelector('#switch-auth').addEventListener('click', function (event) {
      event.preventDefault(); openLogin(isRegister ? 'login' : 'register');
    });
    modalRoot.querySelector('#modal-guest').addEventListener('click', function () { closeModal(); guestLogin(); });
    modalRoot.querySelector('#auth-form').addEventListener('submit', async function (event) {
      event.preventDefault();
      var form = event.target;
      var button = form.querySelector('button[type=submit]');
      button.disabled = true;
      try {
        var data = await api('/auth/' + (isRegister ? 'register' : 'login'), {
          method: 'POST', auth: false,
          body: { username: form.username.value.trim(), password: form.password.value }
        });
        setAuth(data);
        closeModal();
        toast(isRegister ? '注册成功，已为你生成个性化推荐' : '登录成功');
        navigate('/');
      } catch (error) {
        toast(error.message, 'error');
        button.disabled = false;
      }
    });
  }

  async function guestLogin() {
    try {
      var data = await api('/auth/guest', { method: 'POST', auth: false });
      setAuth(data);
      toast('已进入游客模式');
      navigate('/');
    } catch (error) { toast(error.message, 'error'); }
  }

  async function renderHome() {
    loading();
    var user = currentUser();
    var hot = [];
    var rec = null;
    try {
      hot = (await api('/hot?size=20')).items || [];
    } catch (error) {
      errorBox(error.message); return;
    }
    if (user) {
      try {
        rec = await api('/recommend?user_id=' + encodeURIComponent(user.user_id) + '&size=20');
      } catch (error) { rec = null; }
    }

    var heroMovie = hot[0] || {};
    var chips = GENRES.slice(0, 8).map(function (genre) {
      return '<a class="chip" href="/search?genre=' + encodeURIComponent(genre) + '" data-link>' + escapeHtml(genre) + '</a>';
    }).join('');

    var html =
      '<section class="hero">' +
      '<div class="hero-content">' +
      '<span class="eyebrow">DATA DRIVEN CINEMA</span>' +
      '<h1>发现下一部<br><em>让你心动</em>的电影</h1>' +
      '<p>基于 Hadoop + Hive 数据仓库与协同过滤算法，从海量评分中为你挑选值得一看的影片。</p>' +
      '<div class="hero-actions">' +
      '<button class="btn btn-primary" id="hero-explore">' + (user ? '查看我的推荐' : '游客体验推荐') + '</button>' +
      (user ? '' : '<button class="btn" id="hero-login">登录账号</button>') +
      '</div>' +
      '<div class="hero-meta"><div><strong>' + (heroMovie.title ? '★ ' + ratingText(heroMovie.rating || heroMovie.score) : '—') +
      '</strong>今日高分</div><div><strong>' + escapeHtml(heroMovie.title || '好电影') + '</strong>热门榜首</div>' +
      '<div><strong>Hive</strong> 离线计算</div></div>' +
      '</div></section>';

    if (user && rec && rec.items && rec.items.length) {
      html += '<section class="section"><div class="section-head"><h2>为你推荐 <small>' +
        escapeHtml(rec.algo_version || '') + ' · ' + escapeHtml(rec.source || '') + '</small></h2>' +
        '<span class="sub">根据你的行为实时调整</span></div>' + gridHtml(rec.items) + '</section>';
    }

    html += '<section class="section"><div class="section-head"><h2>热门榜单 <small>全站口碑精选</small></h2>' +
      '<a class="sub" href="/search?sort=score" data-link>查看全部 →</a></div>' + gridHtml(hot.slice(0, 18)) + '</section>';

    html += '<section class="section"><div class="section-head"><h2>按类型探索</h2></div>' +
      '<div class="chips">' + chips + '</div></section>';

    app.innerHTML = html;
    document.getElementById('hero-explore').addEventListener('click', function () {
      if (currentUser()) {
        var target = document.querySelector('.section');
        if (target) target.scrollIntoView({ behavior: 'smooth' });
      } else { guestLogin(); }
    });
    var heroLogin = document.getElementById('hero-login');
    if (heroLogin) heroLogin.addEventListener('click', function () { openLogin(); });
  }

  function paramsFromUrl() {
    return new URLSearchParams(location.search);
  }

  function setParam(name, value) {
    var params = paramsFromUrl();
    if (value === '' || value == null) params.delete(name); else params.set(name, value);
    if (name !== 'page') params.delete('page');
    history.replaceState({}, '', location.pathname + (params.toString() ? '?' + params.toString() : ''));
  }

  async function renderSearch() {
    var params = paramsFromUrl();
    var query = params.get('q') || '';
    var genre = params.get('genre') || '';
    var yearFrom = params.get('year_from') || '';
    var yearTo = params.get('year_to') || '';
    var page = Math.max(1, parseInt(params.get('page') || '1', 10) || 1);
    var size = 20;

    app.innerHTML =
      '<section class="section" style="margin-top:8px">' +
      '<div class="section-head"><h2>找电影</h2><span class="sub">关键词 · 类型 · 年份组合筛选</span></div>' +
      '<form class="search-panel" id="search-form"><div class="search-grid">' +
      '<div class="field"><label>关键词</label><input name="q" value="' + escapeHtml(query) + '" placeholder="片名 / 导演 / 演员" /></div>' +
      '<div class="field"><label>类型</label><select name="genre"><option value="">全部类型</option>' +
      GENRES.map(function (g) { return '<option value="' + escapeHtml(g) + '"' + (g === genre ? ' selected' : '') + '>' + escapeHtml(g) + '</option>'; }).join('') +
      '</select></div>' +
      '<div class="field"><label>起始年份</label><input name="year_from" type="number" min="1900" max="2035" value="' + escapeHtml(yearFrom) + '" placeholder="如 2010" /></div>' +
      '<div class="field"><label>结束年份</label><input name="year_to" type="number" min="1900" max="2035" value="' + escapeHtml(yearTo) + '" placeholder="如 2025" /></div>' +
      '<button class="btn btn-primary" type="submit">搜索</button>' +
      '</div></form><div id="search-results"><div class="loading"><div class="spinner"></div><p>正在搜索…</p></div></div>' +
      '</section>';

    document.getElementById('search-form').addEventListener('submit', function (event) {
      event.preventDefault();
      var form = event.target;
      var next = new URLSearchParams();
      ['q', 'genre', 'year_from', 'year_to'].forEach(function (name) {
        if (form.elements[name].value.trim()) next.set(name, form.elements[name].value.trim());
      });
      history.pushState({}, '', '/search?' + next.toString());
      render();
    });

    var target = '/movies/search?size=' + size + '&page=' + page;
    if (query) target += '&q=' + encodeURIComponent(query);
    if (genre) target += '&genre=' + encodeURIComponent(genre);
    if (yearFrom) target += '&year_from=' + encodeURIComponent(yearFrom);
    if (yearTo) target += '&year_to=' + encodeURIComponent(yearTo);

    try {
      var data = await api(target);
      var pages = data.pages || 0;
      var html = '<div class="section-head"><span class="sub">共 ' + (data.total || 0) + ' 部影片 · 第 ' + data.page + ' / ' + (pages || 1) + ' 页</span></div>' + gridHtml(data.items);
      if (pages > 1) {
        html += '<div class="pagination">' +
          '<button class="btn btn-sm" data-page="' + Math.max(1, page - 1) + '"' + (page <= 1 ? ' disabled' : '') + '>上一页</button>' +
          '<span class="page-info">' + page + ' / ' + pages + '</span>' +
          '<button class="btn btn-sm" data-page="' + Math.min(pages, page + 1) + '"' + (page >= pages ? ' disabled' : '') + '>下一页</button></div>';
      }
      document.getElementById('search-results').innerHTML = html;
      document.querySelectorAll('[data-page]').forEach(function (button) {
        button.addEventListener('click', function () {
          setParam('page', button.getAttribute('data-page'));
          render();
        });
      });
    } catch (error) {
      document.getElementById('search-results').innerHTML = '<div class="error-box">' + escapeHtml(error.message) + '</div>';
    }
  }

  async function renderDetail(subjectId) {
    loading();
    var data;
    try { data = await api('/movies/' + encodeURIComponent(subjectId)); }
    catch (error) { errorBox(error.message); return; }

    var stats = [
      { label: '豆瓣评分', value: ratingText(data.rating) },
      { label: '评价人数', value: (data.rating_count || 0).toLocaleString() },
      { label: '上映年份', value: data.year || '—' },
      { label: '片长', value: data.duration_min ? data.duration_min + ' 分钟' : '—' }
    ].map(function (item) {
      return '<div class="stat-box"><span>' + item.label + '</span><strong>' + escapeHtml(item.value) + '</strong></div>';
    }).join('');

    var info = [
      ['类型', (data.genres || []).join(' / ')],
      ['导演', (data.directors || []).join(' / ')],
      ['主演', (data.actors || []).slice(0, 6).join(' / ')],
      ['国家/地区', (data.countries || []).join(' / ')],
      ['语言', (data.languages || []).join(' / ')]
    ].filter(function (row) { return row[1]; }).map(function (row) {
      return '<div class="detail-section"><h3>' + row[0] + '</h3><p>' + escapeHtml(row[1]) + '</p></div>';
    }).join('');

    app.innerHTML =
      '<a href="/" data-link class="btn btn-sm btn-ghost" style="margin-bottom:14px">← 返回首页</a>' +
      '<div class="detail-wrap"><div><div class="detail-poster">' + posterTag(data) + '</div>' +
      '<div class="feedback-panel"><h3>这部电影怎么样？</h3><div class="feedback-row">' +
      '<button class="btn btn-sm" id="btn-click">看过</button>' +
      '<button class="btn btn-sm" id="btn-favorite">收藏</button>' +
      '<div class="stars" id="stars">' + [1,2,3,4,5].map(function (n) {
        return '<button class="star" data-value="' + n + '" title="' + n + ' 星">★</button>';
      }).join('') + '</div></div><p class="hint" style="margin:8px 0 0">评分与收藏会实时影响你的推荐结果</p></div></div>' +
      '<div><h1>' + escapeHtml(data.title) + '</h1>' +
      '<div class="detail-original">' + escapeHtml(data.original_title || '') + ' · ' + escapeHtml(data.year || '') + '</div>' +
      '<div class="detail-stats">' + stats + '</div>' + info +
      '<div class="detail-section"><h3>剧情简介</h3><p>' + escapeHtml(data.intro || '暂无剧情简介。') + '</p></div>' +
      '<div class="detail-section"><h3>相似影片</h3>' + gridHtml(data.similar || []) + '</div>' +
      '</div></div>';

    function sendFeedback(action, value) {
      if (!currentUser()) {
        toast('请先登录或开启游客体验', 'error'); openLogin(); return;
      }
      api('/feedback', {
        method: 'POST',
        body: { user_id: currentUser().user_id, subject_id: subjectId, action: action, value: value || 1 }
      }).then(function () {
        toast(action === 'rate' ? '评分成功，推荐已更新' : action === 'favorite' ? '已收藏' : '已记录');
        document.getElementById('btn-favorite').textContent = action === 'favorite' ? '已收藏 ✓' : '收藏';
      }).catch(function (error) { toast(error.message, 'error'); });
    }

    document.getElementById('btn-click').addEventListener('click', function () { sendFeedback('click', 1); });
    document.getElementById('btn-favorite').addEventListener('click', function () { sendFeedback('favorite', 1); });
    document.querySelectorAll('.star').forEach(function (button) {
      button.addEventListener('click', function () {
        var value = Number(button.getAttribute('data-value'));
        document.querySelectorAll('.star').forEach(function (star) {
          star.classList.toggle('on', Number(star.getAttribute('data-value')) <= value);
        });
        sendFeedback('rate', value);
      });
    });
  }

  function renderAbout() {
    app.innerHTML =
      '<section class="section" style="margin-top:8px"><h2>关于 MovieRec</h2>' +
      '<p style="color:var(--muted);max-width:780px">MovieRec 是一套完整落地的电影推荐系统：采集 → HDFS/Hive 数据仓库 → ' +
      'ItemCF + 内容相似 + 热度融合 → MySQL / Redis 在线服务 → FastAPI → Web。所有组件在一台 Linux 主机上通过 Docker Compose 编排。</p>' +
      '<div class="grid" style="margin-top:24px">' +
      ['数据采集', '四层数仓', '混合推荐', '在线接口', '可观测性', '一键部署'].map(function (title, index) {
        return '<div class="card" style="padding:18px"><strong style="color:var(--gold)">0' + (index + 1) + '</strong>' +
          '<h3 style="margin:8px 0 4px">' + title + '</h3><p class="card-sub">' +
          ['限速合规爬虫 + WebHDFS 入库', 'ODS / DWD / DWS / ADS 分层建模', '协同过滤、内容相似与冷启动兜底',
            'Redis → MySQL → Hive 三级降级', '健康检查、Prometheus 指标与任务台账',
            'GitHub Actions 构建镜像，一条命令启动'].join(' · ').split(' · ')[index] + '</p></div>';
      }).join('') + '</div></section>';
  }

  function renderNotFound() {
    app.innerHTML = '<div class="empty"><h2>页面不存在</h2><p><a href="/" data-link style="color:var(--gold)">回到首页</a></p></div>';
  }

  async function render() {
    renderHeader();
    var path = location.pathname;
    if (path === '/') return renderHome();
    if (path === '/search') return renderSearch();
    if (path === '/about') return renderAbout();
    var match = path.match(/^\/movie\/([^/]+)$/);
    if (match) return renderDetail(decodeURIComponent(match[1]));
    renderNotFound();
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

  document.getElementById('header-search').addEventListener('submit', function (event) {
    event.preventDefault();
    var value = event.target.elements.q.value.trim();
    navigate('/search' + (value ? '?q=' + encodeURIComponent(value) : ''));
  });

  window.addEventListener('popstate', render);

  render();
})();
