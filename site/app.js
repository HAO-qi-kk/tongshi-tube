/* 通事资讯站 · 前端逻辑（原生 JS，无构建步骤）
 * 数据来源：file:// 打开时读取 feeds-data.js 中的 window.TONGSHI_DATA；
 *           http(s) 打开时优先请求 ../data/feeds.json，若更新则使用，失败则回退到 feeds-data.js。
 * 本地状态：localStorage（收藏 / 已读已看 / 稍后再看 / 停用信源 / 自定义信源 / 主题）。
 */
(function () {
  'use strict';

  var LS = {
    fav: 'tongshi.favorites',
    read: 'tongshi.read',
    later: 'tongshi.later',
    muted: 'tongshi.mutedSources',
    custom: 'tongshi.customSources',
    theme: 'tongshi.theme',
    prefs: 'tongshi.prefs'
  };
  var PAGE = 60;
  var SH_OFFSET = 8 * 3600 * 1000;

  // ---------------------------------------------------------------- utils
  function $(sel, root) { return (root || document).querySelector(sel); }
  function $$(sel, root) { return Array.prototype.slice.call((root || document).querySelectorAll(sel)); }
  function esc(s) {
    return String(s == null ? '' : s).replace(/[&<>"']/g, function (c) {
      return { '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' }[c];
    });
  }
  function load(key, def) {
    try { var v = localStorage.getItem(key); return v ? JSON.parse(v) : def; } catch (e) { return def; }
  }
  function save(key, val) { try { localStorage.setItem(key, JSON.stringify(val)); } catch (e) { /* 隐私模式等 */ } }
  var toastTimer;
  function toast(msg) {
    var t = $('#toast'); t.textContent = msg; t.hidden = false;
    clearTimeout(toastTimer); toastTimer = setTimeout(function () { t.hidden = true; }, 2200);
  }
  function parseUTC(s) { if (!s) return null; var t = Date.parse(s); return isNaN(t) ? null : t; }
  function parseSH(s) { // "YYYY-MM-DD HH:MM"（上海时间）
    if (!s) return null;
    var m = /^(\d{4})-(\d{2})-(\d{2})[ T](\d{2}):(\d{2})/.exec(s);
    if (!m) return null;
    return Date.UTC(+m[1], +m[2] - 1, +m[3], +m[4], +m[5]) - SH_OFFSET;
  }
  function pad(n) { return (n < 10 ? '0' : '') + n; }
  function fmtSH(ts, withYear) {
    if (ts == null) return '';
    var d = new Date(ts + SH_OFFSET);
    var md = pad(d.getUTCMonth() + 1) + '-' + pad(d.getUTCDate());
    return (withYear ? d.getUTCFullYear() + '-' : '') + md + ' ' + pad(d.getUTCHours()) + ':' + pad(d.getUTCMinutes());
  }
  function relTime(ts) {
    if (ts == null) return '';
    var diff = (Date.now() - ts) / 1000;
    if (diff < 0) diff = 0;
    if (diff < 60) return '刚刚';
    if (diff < 3600) return Math.floor(diff / 60) + ' 分钟前';
    if (diff < 86400) return Math.floor(diff / 3600) + ' 小时前';
    if (diff < 86400 * 30) return Math.floor(diff / 86400) + ' 天前';
    return Math.floor(diff / (86400 * 30)) + ' 个月前';
  }
  function fmtDuration(sec) {
    if (sec == null) return '';
    sec = Math.round(sec);
    var h = Math.floor(sec / 3600), m = Math.floor((sec % 3600) / 60), s = sec % 60;
    return h ? h + ':' + pad(m) + ':' + pad(s) : m + ':' + pad(s);
  }
  function fmtViews(n) {
    if (n == null) return '';
    if (n >= 10000 && n < 1e8) return (n / 10000).toFixed(n >= 1e6 ? 0 : 1) + ' 万次观看';
    if (n >= 1e8) return (n / 1e8).toFixed(1) + ' 亿次观看';
    return n + ' 次观看';
  }
  function fmtCompact(n) {
    if (n == null) return '';
    if (n >= 1e8) return (n / 1e8).toFixed(1) + '亿';
    if (n >= 1e4) return (n / 1e4).toFixed(n >= 1e6 ? 0 : 1) + '万';
    if (n >= 1e3) return (n / 1e3).toFixed(1) + '千';
    return String(n);
  }
  function fmtEngagement(v) {
    var parts = [];
    if (v.views != null) parts.push(fmtCompact(v.views) + '播放');
    if (v.likes != null) parts.push(fmtCompact(v.likes) + '赞');
    return parts.join(' · ');
  }
  function debounce(fn, ms) { var t; return function () { var a = arguments, c = this; clearTimeout(t); t = setTimeout(function () { fn.apply(c, a); }, ms); }; }

  // ---------------------------------------------------------------- state
  var state = {
    data: null,
    clusterOpen: {},
    view: 'news',
    news: { window: '24', cat: 'all', q: '', source: '', sort: 'rank', hideRead: false, limit: PAGE },
    yt: { window: '48', track: 'all', q: '', channel: '', duration: 'all', hideWatched: false, hideShorts: true, limit: PAGE },
    papers: { topic: 'all', q: '' },
    macro: { sub: 'cninfo', ticker: 'all' },
    cninfo: { event: 'all', q: '' },
    dir: { board: 'all', sector: 'all', layer: 'all', q: '', atlasOnly: false, limit: 60 },
    fav: load(LS.fav, {}),
    read: load(LS.read, {}),
    later: load(LS.later, {}),
    muted: load(LS.muted, {}),
    custom: load(LS.custom, []),
    index: {},
    tv: { current: null, history: [] },
    player: null
  };
  var prefs = load(LS.prefs, {});
  ['window', 'sort', 'hideRead'].forEach(function (k) { if (prefs['news.' + k] !== undefined) state.news[k] = prefs['news.' + k]; });
  ['window', 'hideWatched', 'hideShorts', 'duration'].forEach(function (k) { if (prefs['yt.' + k] !== undefined) state.yt[k] = prefs['yt.' + k]; });
  function savePrefs() {
    save(LS.prefs, {
      'news.window': state.news.window, 'news.sort': state.news.sort, 'news.hideRead': state.news.hideRead,
      'yt.window': state.yt.window, 'yt.hideWatched': state.yt.hideWatched, 'yt.hideShorts': state.yt.hideShorts, 'yt.duration': state.yt.duration
    });
  }

  // ---------------------------------------------------------------- data
  function normalizeData(d) {
    d.items = d.items || [];
    d.videos = d.videos || d.items.filter(function (it) { return it.kind === 'video'; });
    // videos 与 items 可能是不同对象副本：按 id 复用 items 中的对象，保证 _ts 等派生字段一致
    var byId = {};
    d.items.forEach(function (it) { byId[it.id] = it; });
    d.videos = d.videos.map(function (v) { return byId[v.id] || v; });
    d.categories = d.categories || [];
    d.youtube_tracks = d.youtube_tracks || [];
    d.sources = d.sources || [];
    d.items.forEach(function (it) {
      it._ts = parseUTC(it.published_utc);
      if (it._ts == null) it._ts = parseSH(it.first_seen_shanghai);
      it._noPub = !it.published_utc;
      it._hay = ((it.title || '') + ' ' + (it.source_name || '') + ' ' + (it.summary || '') + ' ' + (it.also_in || []).join(' ')).toLowerCase();
      state.index[it.id] = it;
    });
    if (d.papers && Array.isArray(d.papers.items)) {
      d.papers.items.forEach(function (x) { if (!state.index[x.id]) state.index[x.id] = x; });
    }
    return d;
  }

  function loadData() {
    var embedded = window.TONGSHI_DATA || null;
    var isHttp = location.protocol === 'http:' || location.protocol === 'https:';
    if (!isHttp || typeof fetch !== 'function') return Promise.resolve(embedded);
    return fetch('../data/feeds.json', { cache: 'no-store' })
      .then(function (r) { if (!r.ok) throw new Error('HTTP ' + r.status); return r.json(); })
      .then(function (j) {
        if (embedded && embedded.updated_at_utc && j.updated_at_utc && embedded.updated_at_utc > j.updated_at_utc) return embedded;
        return j;
      })
      .catch(function () { return embedded; });
  }

  // ---------------------------------------------------------------- filtering helpers
  function isMuted(it) { return !!state.muted[it.source_id]; }
  function catName(id) {
    var c = (state.data.categories || []).filter(function (x) { return x.id === id; })[0];
    return c ? (c.short || c.name) : id;
  }
  function trackName(id) {
    var t = (state.data.youtube_tracks || []).filter(function (x) { return x.id === id; })[0];
    return t ? t.name : id;
  }
  function inWindow(it, w) {
    if (w === 'all') return true;
    if (it._ts == null) return false;
    return (Date.now() - it._ts) <= (+w) * 3600 * 1000;
  }
  function matchQ(it, q) { return !q || it._hay.indexOf(q.toLowerCase()) !== -1; }
  function windowLabel(w) { return w === '24' ? '24 小时今日要闻流' : w === '48' ? '48 小时前沿资讯' : w === '168' ? '近 7 天资讯' : '全部资讯'; }

  function newsItems() {
    var f = state.news;
    var list = state.data.items.filter(function (it) {
      if (isMuted(it)) return false;
      if (f.cat === 'all') { if (it.category === 'youtube' && it.is_short) return false; }
      else if (it.category !== f.cat) return false;
      if (f.cat === 'youtube' && it.is_short) return false;
      if (f.source && it.source_id !== f.source) return false;
      if (!inWindow(it, f.window)) return false;
      if (f.hideRead && state.read[it.id]) return false;
      if (!matchQ(it, f.q)) return false;
      if (it.clustered_into && !f.q) return false;   // 从属报道折叠进主条目的「多源」展开
      return true;
    });
    if (f.sort === 'time') list.sort(function (a, b) { return (b._ts || 0) - (a._ts || 0); });
    else list.sort(function (a, b) { return (b.score || 0) - (a.score || 0) || (b._ts || 0) - (a._ts || 0); });
    return list;
  }

  function durationOk(v, d) {
    if (d === 'all') return true;
    var s = v.duration_seconds;
    if (s == null) return false;
    if (d === 's') return s < 600;
    if (d === 'm') return s >= 600 && s < 1800;
    if (d === 'l') return s >= 1800 && s < 3600;
    if (d === 'xl') return s >= 3600;
    return true;
  }

  function ytVideos(ignoreWindow) {
    var f = state.yt;
    return state.data.videos.filter(function (v) {
      if (isMuted(v)) return false;
      if (f.track !== 'all' && v.track !== f.track) return false;
      if (f.channel && v.source_id !== f.channel) return false;
      if (!ignoreWindow && !inWindow(v, f.window)) return false;
      if (f.hideShorts && v.is_short) return false;
      if (!durationOk(v, f.duration)) return false;
      if (f.hideWatched && state.read[v.id]) return false;
      if (!matchQ(v, f.q)) return false;
      return true;
    }).sort(function (a, b) { return (b._ts || 0) - (a._ts || 0); });
  }

  // ---------------------------------------------------------------- render: common
  function timeCell(it) {
    if (it._noPub) {
      return '<div class="news-time"><span class="rel">' + esc(relTime(it._ts)) + '</span>' + esc(fmtSH(it._ts)) + '<br><span class="small">首次收录</span></div>';
    }
    return '<div class="news-time"><span class="rel">' + esc(relTime(it._ts)) + '</span>' + esc(fmtSH(it._ts)) + '</div>';
  }

  function actionButtons(it, compact) {
    var id = esc(it.id);
    var cls = compact ? 'act btn-sm' : 'act';
    return '<button class="' + cls + (state.fav[it.id] ? ' on' : '') + '" data-act="fav" data-id="' + id + '" title="收藏">' + (state.fav[it.id] ? '★ 已收藏' : '☆ 收藏') + '</button>' +
      '<button class="' + cls + (state.later[it.id] ? ' on' : '') + '" data-act="later" data-id="' + id + '" title="稍后再看">' + (state.later[it.id] ? '✓ 稍后' : '+ 稍后') + '</button>' +
      '<button class="' + cls + (state.read[it.id] ? ' on' : '') + '" data-act="read" data-id="' + id + '" title="标记已读/已看">' + (state.read[it.id] ? '● 已读' : '○ 已读') + '</button>';
  }

  function cleanDesc(text, maxLen) {
    var t = String(text || '');
    t = t.replace(/https?:\/\/\S+/g, '');
    // 去掉赞助 / 会员推广等样板段
    t = t.split(/\n+/).filter(function (line) {
      return !/^\s*(thanks to our partners|sponsored by|subscribe|订阅|想看更多精彩|加入.{0,12}(VIP|会员)|follow us|follow me|business inquiries|联系)/i.test(line);
    }).join(' ');
    // 去掉句中的赞助 / 推广句
    t = t.split(/(?<=[.!?。！？])\s+/).filter(function (sent) {
      return !/(thanks to [^.!?]{0,60}(sponsor|partner|making this|possible)|sponsored by|brought to you by|made possible (through|by)|use code|promo code|sign up (at|for)|subscribe to|patreon|感谢.{0,20}赞助)/i.test(sent);
    }).join(' ');
    t = t.replace(/\bSponsors?:\s*[^.!?。！？]*?(?=\s[A-Z][a-z]+\s[a-z]|[.!?]|$)/g, '');
    t = t.split(/(?<=[.!?。！？])\s+/).filter(function (sent) {
      return !/(sponsored this video|sponsorship enquiries|business enquiries|get nebula|my link|% off|discount code|affiliate)/i.test(sent);
    }).join(' ');
    t = t.replace(/\(\d{1,2}:\d{2}(?::\d{2})?\)\s*/g, '');          // 时间轴标记
    t = t.replace(/["“”]{2,}/g, '"');
    if (/^["“]/.test(t) && (t.match(/["“”]/g) || []).length % 2 === 1) t = t.replace(/^["“]\s*/, '');
    if (/["”]$/.test(t) && (t.match(/["“”]/g) || []).length % 2 === 1) t = t.replace(/\s*["”]$/, ''); // 残缺引号
    t = t.replace(/\s+/g, ' ').trim();
    maxLen = maxLen || 220;
    if (t.length <= maxLen) return t;
    var cut = t.slice(0, maxLen);
    var m = cut.match(/^[\s\S]*[.!?。！？](?=\s|$)/);
    if (m && m[0].length >= maxLen * 0.5) return m[0].trim();
    var sp = cut.lastIndexOf(' ');
    if (sp >= maxLen * 0.6) cut = cut.slice(0, sp);
    return cut.replace(/[\s,，;；:：]+$/, '') + '…';
  }

  function fmtStarCount(n) {
    if (n == null) return '';
    if (n >= 10000) {
      var v = (n / 10000).toFixed(n >= 100000 ? 0 : 1).replace(/\.0$/, '');
      return v + '万';
    }
    return String(n);
  }

  function articleEngagement(it) {
    if (!it || it.kind === 'video') return '';
    var e = it.engagement || {};
    if (it.source_id === 'hn_top' || (it.points != null && it.hn_rank != null)) {
      var pts = e.score != null ? e.score : it.points;
      var cm = e.comments != null ? e.comments : it.comments;
      if (pts == null) return '';
      return pts + ' 热度' + (cm != null ? ' · ' + cm + ' 评' : '');
    }
    if (it.kind === 'repo' || it.source_id === 'github_trending') {
      var stars = e.stars != null ? e.stars : it.stars;
      var today = e.stars_today != null ? e.stars_today : it.stars_today;
      var parts = [];
      if (stars != null) parts.push('★ ' + fmtStarCount(stars));
      if (today != null) parts.push('今日 +' + today);
      return parts.join(' · ');
    }
    if (it.source_id === 'hf_daily_papers' || it.upvotes != null || e.upvotes != null) {
      var up = e.upvotes != null ? e.upvotes : it.upvotes;
      if (up == null) return '';
      var label = up + ' 赞';
      var hc = e.comments != null ? e.comments : it.comments;
      if (hc != null && hc > 0) label += ' · ' + hc + ' 评';
      return label;
    }
    return '';
  }

  function engagementBadge(it) {
    var t = articleEngagement(it);
    return t ? '<span class="engage-badge">' + esc(t) + '</span>' : '';
  }

  function corroboratedBadge(it) {
    var n = it.corroborated_count || 0;
    if (n < 2) return '';
    if ((it.cluster_count || 0) > 1 && it.related_links && it.related_links.length) return '';
    return '<span class="engage-badge corr">' + n + ' 源报道</span>';
  }

  function clusterHtml(it) {
    var n = it.corroborated_count || it.cluster_count || 0;
    if (n < 2 || !((it.cluster_count || 0) > 1) || !it.related_links || !it.related_links.length) return '';
    var open = !!state.clusterOpen[it.id];
    var links = it.related_links.map(function (r) {
      return '<li><span class="src">' + esc(r.source_name || '') + '</span><a href="' + esc(r.url) + '" target="_blank" rel="noopener noreferrer">' + esc(r.title || r.url) + '</a></li>';
    }).join('');
    return '<button type="button" class="cluster-badge" data-cluster="' + esc(it.id) + '" aria-expanded="' + open + '" title="展开 / 收起其他来源报道">' + n + ' 源报道</button>' +
      '<ul class="cluster-links" data-cluster-list="' + esc(it.id) + '"' + (open ? '' : ' hidden') + '>' + links + '</ul>';
  }

  function newsRow(it) {
    var isVideo = it.kind === 'video';
    var thumb = isVideo && it.thumbnail ? '<img class="thumb-mini" loading="lazy" src="' + esc(it.thumbnail) + '" alt="">' : '';
    var titleHtml = isVideo
      ? '<a href="#" data-play="' + esc(it.id) + '">' + esc(it.title) + '</a>'
      : '<a href="' + esc(it.url) + '" target="_blank" rel="noopener noreferrer" data-open="' + esc(it.id) + '">' + esc(it.title) + '</a>';
    var meta = '<div class="news-meta"><span class="src-name">' + esc(it.source_name) + '</span>' +
      '<span class="tag cat">' + esc(it.category === 'youtube' && it.track ? trackName(it.track) : catName(it.category)) + '</span>' +
      (it.kind === 'paper' ? '<span class="tag">论文</span>' : '') +
      (it.kind === 'repo' ? '<span class="tag">开源项目</span>' : '') +
      (isVideo && it.duration_seconds != null ? '<span class="tag">' + esc(fmtDuration(it.duration_seconds)) + '</span>' : '') +
      (it.also_in && it.also_in.length && !((it.cluster_count || 0) > 1 && it.related_links && it.related_links.length) ? '<span>亦见于 ' + esc(it.also_in.slice(0, 3).join('、')) + '</span>' : '') +
      (it.discussion_url && it.discussion_url !== it.url ? '<a href="' + esc(it.discussion_url) + '" target="_blank" rel="noopener noreferrer">讨论</a>' : '') +
      engagementBadge(it) +
      corroboratedBadge(it) +
      '</div>';
    return '<article class="news-item' + (thumb ? ' has-thumb' : '') + (state.read[it.id] ? ' is-read' : '') + '" data-id="' + esc(it.id) + '">' +
      timeCell(it) + thumb +
      '<div class="news-body"><h3 class="news-title">' + titleHtml + '</h3>' + meta +
      (it.summary ? '<p class="news-sum">' + esc(isVideo ? cleanDesc(it.summary, 160) : it.summary) + '</p>' : '') +
      clusterHtml(it) + '</div>' +
      '<div class="news-actions">' + actionButtons(it) + '</div></article>';
  }

  // ---------------------------------------------------------------- render: news
  function renderNewsCats() {
    var box = $('#newsCats');
    var f = state.news;
    var counts = {};
    state.data.items.forEach(function (it) {
      if (isMuted(it) || !inWindow(it, f.window)) return;
      counts[it.category] = (counts[it.category] || 0) + 1;
      counts.all = (counts.all || 0) + 1;
    });
    var html = '<button class="cat-tab' + (f.cat === 'all' ? ' active' : '') + '" data-cat="all">全部<span class="n">' + (counts.all || 0) + '</span></button>';
    state.data.categories.forEach(function (c) {
      html += '<button class="cat-tab' + (f.cat === c.id ? ' active' : '') + '" data-cat="' + esc(c.id) + '">' + esc(c.short || c.name) + '<span class="n">' + (counts[c.id] || 0) + '</span></button>';
    });
    box.innerHTML = html;
  }

  function renderNewsSources() {
    var sel = $('#newsSource');
    var f = state.news;
    var srcs = state.data.sources.filter(function (s) {
      if (state.muted[s.id]) return false;
      return f.cat === 'all' || s.category === f.cat;
    });
    var cur = f.source;
    sel.innerHTML = '<option value="">全部来源</option>' + srcs.map(function (s) {
      return '<option value="' + esc(s.id) + '"' + (s.id === cur ? ' selected' : '') + '>' + esc(s.name) + '</option>';
    }).join('');
    if (cur && !srcs.some(function (s) { return s.id === cur; })) { f.source = ''; sel.value = ''; }
  }

  function renderNews() {
    var f = state.news;
    $$('#newsWindow button').forEach(function (b) { b.classList.toggle('active', b.dataset.window === f.window); });
    $('#newsTitle').textContent = windowLabel(f.window);
    renderNewsCats();
    renderNewsSources();
    var list = newsItems();
    var unread = list.filter(function (it) { return !state.read[it.id]; }).length;
    $('#newsMeta').textContent = '共 ' + list.length + ' 条 · 未读 ' + unread + ' 条 · 时间均为上海时间（UTC+8）' +
      (f.sort === 'rank' ? ' · 按来源权重与时效排序' : ' · 按发布时间排序');
    var shown = list.slice(0, f.limit);
    $('#newsList').innerHTML = shown.length ? shown.map(newsRow).join('') : '<div class="empty">当前筛选条件下没有内容。</div>';
    $('#newsMore').hidden = list.length <= f.limit;
  }

  // ---------------------------------------------------------------- render: youtube
  function videoCard(v) {
    var dur = v.duration_seconds != null ? fmtDuration(v.duration_seconds) : '';
    return '<article class="video-card' + (state.read[v.id] ? ' is-watched' : '') + '" data-id="' + esc(v.id) + '">' +
      '<div class="thumb" data-play="' + esc(v.id) + '"><img loading="lazy" src="' + esc(v.thumbnail || '') + '" alt="">' +
      (dur ? '<span class="dur' + (v.is_short ? ' short' : '') + '">' + esc(v.is_short ? 'Shorts · ' + dur : dur) + '</span>' : (v.is_short ? '<span class="dur short">Shorts</span>' : '')) +
      (state.read[v.id] ? '<span class="watched-flag">已看</span>' : '') + '</div>' +
      '<h3 class="video-title" data-play="' + esc(v.id) + '">' + esc(v.title) + '</h3>' +
      '<div class="video-meta"><span class="src-name">' + esc(v.source_name) + '</span><span>·</span><span>' + esc(relTime(v._ts)) + '</span><span>·</span><span>' + esc(fmtSH(v._ts)) + '</span>' +
      (v.track ? '<span class="tag">' + esc(trackName(v.track)) + '</span>' : '') +
      (fmtEngagement(v) ? '<span class="engagement">' + esc(fmtEngagement(v)) + '</span>' : '') + '</div>' +
      '<div class="video-actions">' + actionButtons(v, true) + '</div></article>';
  }

  function renderYtTracks() {
    var f = state.yt;
    var counts = {};
    state.data.videos.forEach(function (v) {
      if (isMuted(v) || !inWindow(v, f.window) || (f.hideShorts && v.is_short)) return;
      counts[v.track] = (counts[v.track] || 0) + 1; counts.all = (counts.all || 0) + 1;
    });
    var html = '<button class="cat-tab' + (f.track === 'all' ? ' active' : '') + '" data-track="all">全部<span class="n">' + (counts.all || 0) + '</span></button>';
    state.data.youtube_tracks.forEach(function (t) {
      html += '<button class="cat-tab' + (f.track === t.id ? ' active' : '') + '" data-track="' + esc(t.id) + '">' + esc(t.name) + '<span class="n">' + (counts[t.id] || 0) + '</span></button>';
    });
    $('#ytTracks').innerHTML = html;
  }

  function renderYtChannels() {
    var f = state.yt;
    var chans = state.data.sources.filter(function (s) { return s.category === 'youtube' && !state.muted[s.id] && (f.track === 'all' || s.track === f.track); });
    var cur = f.channel;
    $('#ytChannel').innerHTML = '<option value="">全部频道</option>' + chans.map(function (s) {
      return '<option value="' + esc(s.id) + '"' + (s.id === cur ? ' selected' : '') + '>' + esc(s.name) + '</option>';
    }).join('');
    if (cur && !chans.some(function (s) { return s.id === cur; })) { f.channel = ''; }
  }

  function renderYouTube() {
    var f = state.yt;
    $$('#ytWindow button').forEach(function (b) { b.classList.toggle('active', b.dataset.window === f.window); });
    renderYtTracks();
    renderYtChannels();
    var fresh = state.data.videos.filter(function (v) { return !isMuted(v) && !v.is_short && inWindow(v, '48'); }).length;
    $('#ytFresh').textContent = fresh;
    var list = ytVideos();
    var unwatched = list.filter(function (v) { return !state.read[v.id]; }).length;
    $('#ytMeta').textContent = '共 ' + list.length + ' 个视频 · 未看 ' + unwatched + ' 个 · 48 小时内新视频 ' + fresh + ' 个 · 上海时间（UTC+8）';
    var shown = list.slice(0, f.limit);
    $('#ytGrid').innerHTML = shown.length ? shown.map(videoCard).join('') : '<div class="empty">当前筛选条件下没有视频。可切换到「全部」时间范围。</div>';
    $('#ytMore').hidden = list.length <= f.limit;
  }

  // ---------------------------------------------------------------- render: library
  var LIB = { favorites: { key: 'fav', title: '收藏' }, later: { key: 'later', title: '稍后再看' }, read: { key: 'read', title: '已读 / 已看' } };
  function libraryItems(view) {
    var store = state[LIB[view].key];
    return Object.keys(store).map(function (id) {
      var it = state.index[id];
      if (it) return it;
      var snap = store[id] && store[id].item;
      if (!snap) return null;
      var c = Object.assign({}, snap);
      c._ts = parseUTC(c.published_utc) || parseSH(c.first_seen_shanghai);
      c._noPub = !c.published_utc;
      return c;
    }).filter(Boolean).sort(function (a, b) {
      return (store[b.id].at || 0) - (store[a.id].at || 0);
    });
  }
  function renderLibrary() {
    var view = state.view;
    var list = libraryItems(view);
    $('#libTitle').textContent = LIB[view].title;
    $('#libMeta').textContent = '共 ' + list.length + ' 条 · 仅保存在本浏览器，可用「导出备份」保存';
    $('#libList').innerHTML = list.length ? list.map(newsRow).join('') : '<div class="empty">这里还没有内容。</div>';
  }
  function updateCounts() {
    ['favorites', 'later', 'read'].forEach(function (v) {
      var el = $('[data-count="' + v + '"]');
      if (el) el.textContent = Object.keys(state[LIB[v].key]).length;
    });
  }

  function snapshot(it) {
    return { title: it.title, url: it.url, source_name: it.source_name, source_id: it.source_id, category: it.category, track: it.track,
      kind: it.kind, summary: it.summary, published_utc: it.published_utc, published_shanghai: it.published_shanghai,
      first_seen_shanghai: it.first_seen_shanghai, video_id: it.video_id, thumbnail: it.thumbnail, duration_seconds: it.duration_seconds,
      is_short: it.is_short, discussion_url: it.discussion_url };
  }
  function toggleStore(name, id) {
    var store = state[name];
    var it = state.index[id];
    if (store[id]) delete store[id];
    else store[id] = { at: Date.now(), item: it ? snapshot(it) : null };
    save(LS[name], store);
    updateCounts();
  }
  function markRead(id, on) {
    if (on === false) { delete state.read[id]; }
    else if (!state.read[id]) { var it = state.index[id]; state.read[id] = { at: Date.now(), item: it ? snapshot(it) : null }; }
    save(LS.read, state.read);
    updateCounts();
  }

  // ---------------------------------------------------------------- render: weekly / papers / macro
  function renderWeekly() {
    var w = state.data && state.data.weekly;
    if (!w) {
      $('#weeklyContent').innerHTML = '<div class="empty">暂无本周精华数据，请先运行 ./update_local.sh。</div>';
      return;
    }
    $('#weeklyTitle').textContent = '本周硬核精华 · ' + (w.week_id || '');
    $('#weeklyMeta').textContent = (w.range_label || '') + ' · 精选 ' + (w.total_selected || 0) + ' 条（近 7 天共 ' + (w.total_items_7d || 0) + ' 条）· 更新于 ' + (w.updated_at_shanghai || '') + ' (UTC+8)';
    var arcs = (w.archives || []).slice(0, 6);
    var isFile = location.protocol === 'file:';
    $('#weeklyArchives').innerHTML = arcs.length
      ? '<div class="archive-pills">' + arcs.map(function (a) {
          var href = isFile ? a.local_path : a.github_url;
          return '<a class="archive-pill" href="' + esc(href) + '" target="_blank" rel="noopener noreferrer">归档 ' + esc(a.week_id) + '</a>';
        }).join('') + '</div>'
      : '';
    var html = (w.categories || []).map(function (cat) {
      if (!cat.items || !cat.items.length) return '';
      var rows = cat.items.map(function (it) {
        var full = state.index[it.id] || it;
        return newsRow(full);
      }).join('');
      return '<div class="weekly-cat"><div class="weekly-cat-head"><h3>' + esc(cat.name) + '</h3><span class="muted">精选 ' + cat.items.length + ' / 近 7 天 ' + (cat.count_7d || 0) + ' 条</span></div><div class="news-list">' + rows + '</div></div>';
    }).join('');
    $('#weeklyContent').innerHTML = html || '<div class="empty">本周暂无精选条目。</div>';
  }

  function renderPapers() {
    var pr = state.data && state.data.papers;
    if (!pr) {
      $('#paperList').innerHTML = '<div class="empty">暂无论文雷达数据，请先运行 ./update_local.sh。</div>';
      return;
    }
    var pf = state.papers;
    $('#papersMeta').textContent = '定向追踪 ' + (pr.topics ? pr.topics.length : 0) + ' 个前沿方向 · 扫描 ' + (pr.total_scanned || 0) + ' 篇，命中 ' + (pr.total_matched || 0) + ' 篇';
    var thtml = '<button class="cat-tab' + (pf.topic === 'all' ? ' active' : '') + '" data-ptopic="all">全部命中<span class="n">' + (pr.items ? pr.items.length : 0) + '</span></button>';
    (pr.topics || []).forEach(function (t) {
      thtml += '<button class="cat-tab' + (pf.topic === t.id ? ' active' : '') + '" data-ptopic="' + esc(t.id) + '">' + esc(t.name) + '<span class="n">' + (t.count || 0) + '</span></button>';
    });
    $('#paperTopics').innerHTML = thtml;

    var q = (pf.q || '').trim().toLowerCase();
    var list = (pr.items || []).filter(function (x) {
      if (pf.topic !== 'all' && (!x.topics || x.topics.indexOf(pf.topic) === -1)) return false;
      if (q) {
        var hay = ((x.title || '') + ' ' + (x.summary || '') + ' ' + (x.source_name || '') + ' ' + (x.arxiv_id || '')).toLowerCase();
        if (hay.indexOf(q) === -1) return false;
      }
      return true;
    });

    if (!list.length) {
      $('#paperList').innerHTML = '<div class="empty">当前筛选条件下暂无匹配论文。</div>';
      return;
    }
    $('#paperList').innerHTML = list.map(function (x) {
      var tags = (x.topic_names || []).map(function (n) { return '<span class="paper-tag">' + esc(n) + '</span>'; }).join('');
      var links = '<div class="paper-links">' +
        '<a href="' + esc(x.url) + '" target="_blank" rel="noopener noreferrer" data-open="' + esc(x.id) + '">阅读原文</a>' +
        (x.arxiv_url && x.arxiv_url !== x.url ? '<a href="' + esc(x.arxiv_url) + '" target="_blank" rel="noopener noreferrer" data-open="' + esc(x.id) + '">arXiv 摘要</a>' : '') +
        (x.pdf_url ? '<a class="pdf-link" href="' + esc(x.pdf_url) + '" target="_blank" rel="noopener noreferrer" data-open="' + esc(x.id) + '">直达 PDF</a>' : '') +
        '</div>';
      return '<article class="news-item' + (state.read[x.id] ? ' is-read' : '') + '" data-id="' + esc(x.id) + '">' +
        '<div class="news-time"><span class="abs">' + esc((x.published_shanghai || '').slice(5) || '近期') + '</span></div>' +
        '<div class="news-body"><h3 class="news-title"><a href="' + esc(x.url) + '" target="_blank" rel="noopener noreferrer" data-open="' + esc(x.id) + '">' + esc(x.title) + '</a></h3>' +
        '<div class="news-meta"><span class="src-name">' + esc(x.source_name) + '</span>' + tags + engagementBadge(x) + corroboratedBadge(x) + '</div>' +
        (x.summary ? '<p class="news-sum">' + esc(x.summary) + '</p>' : '') +
        links + '</div>' +
        '<div class="news-actions">' + actionButtons(x) + '</div></article>';
    }).join('');
  }

  function secReadableTitle(f) {
    var t = f.title || f.description || '';
    // 兼容旧数据：去掉「外国发行人临时报告」等占位标签与 Items 代号
    t = t.replace(/（Items?:[^）]*）/g, '').replace(/^(重大事项临时报告|外国发行人临时报告|季度财务报告|年度财务报告|外国发行人年报)(（修订）)?\s*(·\s*)?/, '').trim();
    if (!t) t = (f.company || f.ticker || '') + ' ' + (f.form || '') + ' 公告';
    if (f.company && t.indexOf(f.company) !== 0 && t.indexOf(f.ticker) !== 0) t = f.company + ' · ' + t;
    return t;
  }

  function secEventClass(ev) {
    if (/年报/.test(ev)) return 'annual';
    if (/季报|业绩/.test(ev)) return 'earnings';
    if (/营收/.test(ev)) return 'revenue';
    if (/扩产|资本/.test(ev)) return 'capex';
    if (/并购/.test(ev)) return 'deal';
    if (/协议/.test(ev)) return 'deal';
    if (/债券|债务|融资/.test(ev)) return 'finance';
    return 'other';
  }

  function renderMacro() {
    var mc = (state.data && state.data.macro_calendar) || {};
    var mf = state.macro;
    if (mf.sub === 'all') mf.sub = 'cninfo';
    var cn = mc.cninfo_filings || { items: [] };
    var dir = window.TONGSHI_CHINA_HARDTECH;
    $('#macroMeta').textContent = '巨潮资讯 A 股龙头公告 ' + ((cn.items || []).length) + ' 条（' + (cn.ok_count || 0) + '/' + (cn.company_count || 0) + ' 家）' +
      ' · SEC EDGAR 公告 ' + ((mc.sec_filings || []).length) + ' 条（' + (mc.sec_ok_count || 0) + '/' + (mc.sec_total_count || 0) + ' 家）' +
      ' · 中国硬科技公司库 ' + (dir && dir.r ? dir.r.length : 0) + ' 家' +
      ' · 官方宏观 ' + ((mc.macro_releases || []).length) + ' 条';
    $$('#macroSub button').forEach(function (b) { b.classList.toggle('active', b.dataset.sub === mf.sub); });

    var tbox = $('#macroTickers');
    tbox.hidden = mf.sub !== 'sec';
    $('#cninfoFilters').hidden = mf.sub !== 'cninfo';
    $('#dirFilters').hidden = mf.sub !== 'china';

    if (mf.sub === 'sec') {
      var thtml = '<button class="cat-tab' + (mf.ticker === 'all' ? ' active' : '') + '" data-ticker="all">全部公司<span class="n">' + ((mc.sec_filings || []).length) + '</span></button>';
      (mc.companies || []).forEach(function (c) {
        thtml += '<button class="cat-tab' + (mf.ticker === c.ticker ? ' active' : '') + '" data-ticker="' + esc(c.ticker) + '" title="' + esc(c.name + (c.sector ? ' · ' + c.sector : '')) + '">' + esc(c.ticker) + '<span class="n">' + (c.count || 0) + '</span></button>';
      });
      tbox.innerHTML = thtml;
      var filings = (mc.sec_filings || []).filter(function (f) { return mf.ticker === 'all' || f.ticker === mf.ticker; });
      var rows = filings.length ? filings.map(function (f) {
        return '<div class="sec-row">' +
          '<span class="sec-date">' + esc(f.filing_date) + '</span>' +
          '<span class="sec-ticker">' + esc(f.ticker) + '</span>' +
          '<span class="sec-form">' + esc(f.form) + '</span>' +
          '<div class="sec-desc">' + (f.event_type ? '<span class="sec-event sec-event-' + esc(secEventClass(f.event_type)) + '">' + esc(f.event_type) + '</span>' : '') +
            '<span class="tx">' + esc(secReadableTitle(f)) + '</span></div>' +
          '<a class="sec-open" href="' + esc(f.url) + '" target="_blank" rel="noopener noreferrer">SEC 原文</a>' +
          '</div>';
      }).join('') : '<div class="empty">当前公司暂无已抓取的重大公告。</div>';
      $('#macroContent').innerHTML = '<div class="macro-grid"><div class="macro-block"><h3><span>美股硬科技 SEC EDGAR 官方公告（35 家产业链龙头）</span><span class="muted">8-K / 10-Q / 10-K / 20-F / 6-K · 每家保留最新 ' + 4 + ' 条实质公告</span></h3>' + rows + '</div></div>';
      return;
    }

    if (mf.sub === 'cninfo') {
      renderCninfo(cn);
      return;
    }

    if (mf.sub === 'china') {
      renderDirectory();
      return;
    }

    var rels = mc.macro_releases || [];
    var mrows = rels.length ? rels.map(function (m) {
      return '<article class="news-item" data-id="' + esc(m.id) + '">' +
        '<div class="news-time"><span class="abs">' + esc((m.published_shanghai || '').slice(5) || '官方发布') + '</span></div>' +
        '<div class="news-body"><h3 class="news-title"><a href="' + esc(m.url) + '" target="_blank" rel="noopener noreferrer">' + esc(m.title) + '</a></h3>' +
        '<div class="news-meta"><span class="src-name">' + esc(m.source_name) + '</span><span class="tag">官方发布</span></div>' +
        (m.summary ? '<p class="news-sum">' + esc(m.summary) + '</p>' : '') +
        '</div><div class="news-actions">' + actionButtons(m) + '</div></article>';
    }).join('') : '<div class="empty">暂无官方宏观发布条目。</div>';
    $('#macroContent').innerHTML = '<div class="macro-grid"><div class="macro-block"><h3><span>央行与宏观官方发布时间线</span><span class="muted">BLS · BEA · Fed · ECB · SEC · BIS</span></h3><div class="news-list">' + mrows + '</div></div></div>';
  }

  function cninfoEventClass(ev) {
    if (/年报|半年报/.test(ev)) return 'annual';
    if (/季报|业绩/.test(ev)) return 'earnings';
    if (/合同/.test(ev)) return 'revenue';
    if (/扩产|投资/.test(ev)) return 'capex';
    if (/并购/.test(ev)) return 'deal';
    if (/定增|回购|分红/.test(ev)) return 'finance';
    return 'other';
  }

  function renderCninfo(cn) {
    var cf = state.cninfo;
    var all = cn.items || [];
    var counts = {};
    all.forEach(function (f) { counts[f.event_type] = (counts[f.event_type] || 0) + 1; });
    var order = ['年报', '半年报', '季报', '业绩快报/预告', '重大合同', '扩产/投资', '并购重组', '回购', '定增融资', '研发进展', '分红'];
    var evs = order.filter(function (e) { return counts[e]; }).concat(Object.keys(counts).filter(function (e) { return order.indexOf(e) === -1; }));
    if (cf.event !== 'all' && !counts[cf.event]) cf.event = 'all';
    $('#cninfoEvents').innerHTML = '<span class="pill-label">事件</span><button class="pill' + (cf.event === 'all' ? ' active' : '') + '" data-cev="all">全部<span class="n">' + all.length + '</span></button>' +
      evs.map(function (e) { return '<button class="pill' + (cf.event === e ? ' active' : '') + '" data-cev="' + esc(e) + '">' + esc(e) + '<span class="n">' + counts[e] + '</span></button>'; }).join('');
    var q = (cf.q || '').toLowerCase();
    var list = all.filter(function (f) {
      if (cf.event !== 'all' && f.event_type !== cf.event) return false;
      if (!q) return true;
      return (f.name + ' ' + f.code + ' ' + f.title + ' ' + f.event_type).toLowerCase().indexOf(q) !== -1;
    });
    var rows = list.length ? list.map(function (f) {
      return '<div class="sec-row cninfo-row">' +
        '<span class="sec-date">' + esc(f.date) + '</span>' +
        '<span class="sec-ticker" title="' + esc(f.name) + '">' + esc(f.code) + '</span>' +
        '<span class="cninfo-name"><a href="' + esc(f.stock_url) + '" target="_blank" rel="noopener noreferrer">' + esc(f.name) + '</a></span>' +
        '<div class="sec-desc"><span class="sec-event sec-event-' + esc(cninfoEventClass(f.event_type)) + '">' + esc(f.event_type) + '</span>' +
          '<span class="tx"><a href="' + esc(f.url) + '" target="_blank" rel="noopener noreferrer">' + esc(f.title) + '</a></span></div>' +
        '<a class="sec-open" href="' + esc(f.url) + '" target="_blank" rel="noopener noreferrer">巨潮 PDF</a>' +
        '</div>';
    }).join('') : '<div class="empty">没有符合条件的巨潮公告。</div>';
    $('#macroContent').innerHTML = '<div class="macro-grid"><div class="macro-block"><h3><span>A 股硬科技龙头 · 巨潮资讯官方公告</span><span class="muted">已过滤例行/程序性公告 · 点击直达官方 PDF</span></h3>' + rows + '</div></div>';
  }

  var DIR_PAGE = 60;
  function dirRows() {
    var D = window.TONGSHI_CHINA_HARDTECH;
    if (!D || !D.r) return null;
    if (!state.dirCache) {
      state.dirCache = D.r.map(function (r) {
        var o = {
          code: r[0], orgId: r[1], name: r[2], board: r[3], sector: r[4],
          industry: r[5] >= 0 ? D.i[r[5]] : '', subseg: r[6] >= 0 ? D.g[r[6]] : '',
          layer: r[7], atlas: r[8] >= 0 ? D.a[r[8]] : ''
        };
        o.hay = [o.code, o.name, D.b[o.board], D.s[o.sector], o.industry.replace(/-/g, ' '), o.subseg, D.l[o.layer], o.atlas].join(' ').toLowerCase();
        return o;
      });
    }
    return state.dirCache;
  }

  function pillGroup(label, items, current, attr, counts, total) {
    return '<span class="pill-label">' + label + '</span><button class="pill' + (current === 'all' ? ' active' : '') + '" data-' + attr + '="all">全部<span class="n">' + total + '</span></button>' +
      items.map(function (it, idx) {
        return '<button class="pill' + (String(current) === String(idx) ? ' active' : '') + '" data-' + attr + '="' + idx + '">' + esc(it) + '<span class="n">' + (counts[idx] || 0) + '</span></button>';
      }).join('');
  }

  function renderDirectory() {
    var D = window.TONGSHI_CHINA_HARDTECH;
    var rows = dirRows();
    if (!rows) {
      $('#macroContent').innerHTML = '<div class="empty">中国硬科技公司库数据尚未生成，请先运行 ./update_local.sh。</div>';
      return;
    }
    var f = state.dir;
    var q = (f.q || '').toLowerCase();
    var terms = q ? q.split(/\s+/).filter(Boolean) : [];
    function base(r) { // 搜索 + 图谱开关
      if (f.atlasOnly && !r.atlas) return false;
      for (var i = 0; i < terms.length; i++) if (r.hay.indexOf(terms[i]) === -1) return false;
      return true;
    }
    var pool = rows.filter(base);
    // 各维度计数：在其它维度已筛选的范围内统计
    function pass(r, skip) {
      if (skip !== 'board' && f.board !== 'all' && String(r.board) !== String(f.board)) return false;
      if (skip !== 'sector' && f.sector !== 'all' && String(r.sector) !== String(f.sector)) return false;
      if (skip !== 'layer' && f.layer !== 'all' && String(r.layer) !== String(f.layer)) return false;
      return true;
    }
    var bc = [], sc = [], lc = [];
    pool.forEach(function (r) {
      if (pass(r, 'board')) bc[r.board] = (bc[r.board] || 0) + 1;
      if (pass(r, 'sector')) sc[r.sector] = (sc[r.sector] || 0) + 1;
      if (pass(r, 'layer')) lc[r.layer] = (lc[r.layer] || 0) + 1;
    });
    $('#dirBoards').innerHTML = pillGroup('板块', D.b, f.board, 'dboard', bc, pool.filter(function (r) { return pass(r, 'board'); }).length);
    $('#dirSectors').innerHTML = pillGroup('赛道', D.s, f.sector, 'dsector', sc, pool.filter(function (r) { return pass(r, 'sector'); }).length);
    $('#dirLayers').innerHTML = pillGroup('产业链环节', D.l, f.layer, 'dlayer', lc, pool.filter(function (r) { return pass(r, 'layer'); }).length);

    var list = pool.filter(function (r) { return pass(r, ''); });
    var atlasN = list.filter(function (r) { return !!r.atlas; }).length;
    $('#dirCount').textContent = '共收录 ' + rows.length + ' 家 · 当前筛选 ' + list.length + ' 家（其中产业链图谱核心标的 ' + atlasN + ' 家）· 数据更新 ' + (D.u || '') + '（上海时间）';
    var shown = list.slice(0, f.limit);
    var html = shown.map(function (r) {
      var url = 'http://www.cninfo.com.cn/new/disclosure/stock?stockCode=' + encodeURIComponent(r.code) + '&orgId=' + encodeURIComponent(r.orgId);
      return '<div class="dir-row">' +
        '<span class="dir-code">' + esc(r.code) + '</span>' +
        '<span class="dir-name">' + esc(r.name) + '</span>' +
        '<span class="dir-badges">' +
          '<span class="badge badge-board">' + esc(D.b[r.board]) + '</span>' +
          '<span class="badge badge-sector">' + esc(D.s[r.sector]) + '</span>' +
          '<span class="badge badge-layer badge-layer-' + esc(r.layer) + '">' + esc(D.l[r.layer]) + '</span>' +
          (r.subseg ? '<span class="badge badge-sub">' + esc(r.subseg) + '</span>' : '') +
          (r.atlas ? '<span class="badge badge-atlas" title="' + esc(r.atlas) + '">产业链图谱收录</span>' : '') +
        '</span>' +
        '<span class="dir-ind" title="' + esc(r.industry) + '">' + esc(r.industry.replace(/-/g, ' · ')) + '</span>' +
        '<a class="sec-open" href="' + esc(url) + '" target="_blank" rel="noopener noreferrer">巨潮主页</a>' +
        '</div>';
    }).join('');
    if (!list.length) html = '<div class="empty">没有符合条件的公司，换个关键词试试。</div>';
    if (list.length > shown.length) html += '<div class="dir-more"><button class="btn" id="dirMore">加载更多（已显示 ' + shown.length + ' / ' + list.length + '）</button></div>';
    $('#macroContent').innerHTML = '<div class="dir-list">' + html + '</div>';
  }

  // ---------------------------------------------------------------- views
  function setView(view) {
    state.view = view;
    $$('.view-btn').forEach(function (b) { b.classList.toggle('active', b.dataset.view === view); });
    $('#view-news').hidden = view !== 'news';
    $('#view-youtube').hidden = view !== 'youtube';
    $('#view-weekly').hidden = view !== 'weekly';
    $('#view-papers').hidden = view !== 'papers';
    $('#view-macro').hidden = view !== 'macro';
    $('#view-library').hidden = !(view in LIB);
    if (view === 'news') renderNews();
    else if (view === 'youtube') renderYouTube();
    else if (view === 'weekly') renderWeekly();
    else if (view === 'papers') renderPapers();
    else if (view === 'macro') renderMacro();
    else if (view in LIB) renderLibrary();
    try { history.replaceState(null, '', '#' + view); } catch (e) { /* file:// 某些环境不允许 */ }
    window.scrollTo(0, 0);
  }
  function rerender() {
    if (state.view === 'news') renderNews();
    else if (state.view === 'youtube') renderYouTube();
    else if (state.view === 'weekly') renderWeekly();
    else if (state.view === 'papers') renderPapers();
    else if (state.view === 'macro') renderMacro();
    else if (state.view in LIB) renderLibrary();
  }

  // ---------------------------------------------------------------- player
  function embedUrl(vid) {
    var origin = (location.protocol === 'http:' || location.protocol === 'https:') ? '&origin=' + encodeURIComponent(location.origin) : '';
    return 'https://www.youtube-nocookie.com/embed/' + encodeURIComponent(vid) + '?rel=0&modestbranding=1&autoplay=1&playsinline=1' + origin;
  }
  function videoMetaLine(v) {
    var parts = [v.source_name];
    if (v.track) parts.push(trackName(v.track));
    parts.push('发布于 ' + fmtSH(v._ts, true) + '（上海时间）');
    if (v.duration_seconds != null) parts.push('时长 ' + fmtDuration(v.duration_seconds));
    if (fmtEngagement(v)) parts.push(fmtEngagement(v));
    return parts.join(' · ');
  }
  function playerActionsHtml(v) {
    return '<button class="btn' + (state.fav[v.id] ? ' active' : '') + '" data-act="fav" data-id="' + esc(v.id) + '">' + (state.fav[v.id] ? '★ 已收藏' : '☆ 收藏') + '</button>' +
      '<button class="btn' + (state.later[v.id] ? ' active' : '') + '" data-act="later" data-id="' + esc(v.id) + '">' + (state.later[v.id] ? '✓ 已加入稍后' : '+ 稍后再看') + '</button>' +
      '<button class="btn' + (state.read[v.id] ? ' active' : '') + '" data-act="read" data-id="' + esc(v.id) + '">' + (state.read[v.id] ? '● 已看 · 撤销已看' : '○ 标记已看') + '</button>' +
      '<a class="btn" href="' + esc(v.url) + '" target="_blank" rel="noopener noreferrer">在 YouTube 打开</a>';
  }
  function openPlayer(id) {
    var v = state.index[id];
    if (!v || !v.video_id) return;
    state.player = v;
    $('#playerFrame').src = embedUrl(v.video_id);
    $('#playerTitle').textContent = v.title;
    $('#playerMeta').textContent = videoMetaLine(v);
    $('#playerDesc').textContent = cleanDesc(v.summary);
    $('#playerActions').innerHTML = playerActionsHtml(v);
    $('#playerModal').hidden = false;
    document.body.style.overflow = 'hidden';
    if (!state.read[id]) {
      // 播放即视为已看（可在按钮中撤销）
      markRead(id, true);
      $('#playerActions').innerHTML = playerActionsHtml(v);
    }
  }
  function closePlayer() {
    $('#playerFrame').src = '';
    $('#playerModal').hidden = true;
    state.player = null;
    if ($('#tvModal').hidden) document.body.style.overflow = '';
    rerender();
  }

  // ---------------------------------------------------------------- TV mode
  function tvPool() {
    var all = $('#tvAllSite').checked;
    var list = all
      ? state.data.videos.filter(function (v) { return !isMuted(v) && !v.is_short; })
      : ytVideos(false);
    var unwatched = list.filter(function (v) { return !state.read[v.id]; });
    return unwatched.length ? unwatched : list;
  }
  function tvTune(v) {
    if (!v) {
      $('#tvFrame').src = '';
      $('#tvTitle').textContent = '当前范围内没有可播放的视频';
      $('#tvMeta').textContent = '';
      $('#tvDesc').textContent = '请调整筛选条件，或勾选「全站随机」。';
      state.tv.current = null;
      return;
    }
    state.tv.current = v;
    $('#tvFrame').src = embedUrl(v.video_id);
    $('#tvTitle').textContent = v.title;
    $('#tvMeta').textContent = videoMetaLine(v);
    $('#tvDesc').textContent = cleanDesc(v.summary);
    updateTvButtons();
  }
  function updateTvButtons() {
    var v = state.tv.current;
    $('#tvFav').classList.toggle('active', !!(v && state.fav[v.id]));
    $('#tvLater').classList.toggle('active', !!(v && state.later[v.id]));
    var tw = $('#tvToggleWatched');
    if (tw) { var w = !!(v && state.read[v.id]); tw.textContent = w ? '✓ 已看 · 撤销已看' : '○ 标记已看'; tw.classList.toggle('active', w); }
  }
  function tvNext() {
    var pool = tvPool();
    var cur = state.tv.current;
    var cand = pool.filter(function (v) { return !cur || v.id !== cur.id; });
    if (!cand.length) cand = pool;
    if (!cand.length) { tvTune(null); return; }
    tvTune(cand[Math.floor(Math.random() * cand.length)]);
  }
  function openTV() {
    $('#tvScope').textContent = '· ' + (state.yt.track === 'all' ? '全部赛道' : trackName(state.yt.track)) + ' · 优先未看';
    $('#tvModal').hidden = false;
    document.body.style.overflow = 'hidden';
    tvNext();
  }
  function closeTV() {
    $('#tvFrame').src = '';
    $('#tvModal').hidden = true;
    state.tv.current = null;
    document.body.style.overflow = '';
    rerender();
  }

  // ---------------------------------------------------------------- sources drawer
  function customAsSources() {
    return state.custom.map(function (c) { return c; });
  }
  function statusBadge(s) {
    var st = s.status || (s.ok === false ? 'error' : 'ok');
    if (st === 'cached_fallback') return '<span class="st-badge cached" title="' + esc(s.error || '') + '">缓存</span>';
    if (st === 'error') return '<span class="st-badge error" title="' + esc(s.error || '') + '">异常</span>';
    return '<span class="st-badge">正常</span>';
  }
  function healthCounts(d) {
    var hs = d.health_summary;
    if (hs) return hs;
    var c = { total: 0, ok: 0, not_modified: 0, healthy: 0, cached_fallback: 0, error: 0, problems: [] };
    (d.sources || []).forEach(function (s) {
      c.total++;
      var st = s.status || (s.ok === false ? 'error' : 'ok');
      if (st === 'ok' || st === 'not_modified') { c[st]++; c.healthy++; }
      else if (st === 'cached_fallback' || st === 'error') { c[st]++; c.problems.push({ name: s.name, category: s.category, status: st, reason: s.error }); }
    });
    return c;
  }
  function renderHealth() {
    var pill = $('#healthPill');
    if (!pill || !state.data) return;
    var c = healthCounts(state.data);
    if (!c.total) return;
    var txt = c.healthy + '/' + c.total + ' 源正常' + (c.cached_fallback ? ' · ' + c.cached_fallback + ' 缓存兜底' : '') + (c.error ? ' · ' + c.error + ' 异常' : '');
    $('#healthPillText').textContent = txt;
    pill.classList.toggle('bad', c.error > 0 && c.healthy / c.total < 0.8);
    pill.classList.toggle('warn', !(c.error > 0 && c.healthy / c.total < 0.8) && (c.cached_fallback > 0 || c.error > 0));
    pill.hidden = false;
    var box = $('#healthSummaryBox');
    if (box) {
      var probs = (c.problems || []).map(function (x) {
        return esc(x.name) + '（' + (x.status === 'cached_fallback' ? '缓存' : '异常') + (x.reason ? '：' + esc(x.reason) : '') + '）';
      });
      box.innerHTML = '<b>信源健康：</b>' + esc(txt) + (probs.length ? '<br><span class="muted">' + probs.join('；') + '</span>' : '');
      box.hidden = false;
    }
  }

  function renderSources() {
    var d = state.data;
    var html = '';
    d.categories.forEach(function (c) {
      var srcs = d.sources.filter(function (s) { return s.category === c.id; });
      var customs = customAsSources().filter(function (s) { return s.category === c.id; });
      if (!srcs.length && !customs.length) return;
      html += '<div class="src-group"><h4>' + esc(c.name) + '</h4>';
      srcs.forEach(function (s) {
        var off = !!state.muted[s.id];
        var bad = s.ok === false;
        var desc = (s.track ? trackName(s.track) + ' · ' : '') + (s.tagline || s.url || '');
        if (bad && s.error) desc = (s.status === 'cached_fallback' ? '使用缓存：' : '异常：') + s.error + ' · ' + desc;
        html += '<div class="src-row' + (off ? ' off' : '') + '"><span class="dot' + (bad ? ' bad' : '') + '" title="' + esc(bad ? '上次抓取异常：' + (s.error || '') : '上次抓取正常') + '"></span>' +
          '<div class="src-info"><div class="n">' + esc(s.name) + '</div><div class="d">' + esc(desc) + '</div></div>' +
          statusBadge(s) +
          '<button class="btn btn-sm" data-mute="' + esc(s.id) + '">' + (off ? '启用' : '停用') + '</button></div>';
      });
      customs.forEach(function (s) {
        html += '<div class="src-row"><span class="dot custom" title="自定义"></span>' +
          '<div class="src-info"><div class="n">' + esc(s.name) + ' <span class="tag">自定义</span></div><div class="d">' + esc(s.type === 'youtube' ? s.channel_id : s.url) + '</div></div>' +
          '<button class="btn btn-sm" data-remove-custom="' + esc(s.id) + '">移除</button></div>';
      });
      html += '</div>';
    });
    $('#sourceList').innerHTML = html;
  }
  function fillAddCat() {
    var type = $('#addType').value;
    var sel = $('#addCat');
    if (type === 'youtube') {
      sel.innerHTML = state.data.youtube_tracks.map(function (t) { return '<option value="' + esc(t.id) + '">' + esc(t.name) + '</option>'; }).join('');
      $('#addIdLabel').textContent = '频道 ID（UC 开头）或频道 RSS 链接';
      $('#addId').placeholder = 'UCxxxxxxxxxxxxxxxxxxxxxx';
    } else {
      sel.innerHTML = state.data.categories.filter(function (c) { return c.id !== 'youtube'; }).map(function (c) { return '<option value="' + esc(c.id) + '">' + esc(c.name) + '</option>'; }).join('');
      $('#addIdLabel').textContent = 'RSS / Atom 链接';
      $('#addId').placeholder = 'https://example.com/feed.xml';
    }
  }
  function parseAddInput() {
    var type = $('#addType').value;
    var raw = $('#addId').value.trim();
    if (type === 'youtube') {
      var m = /(UC[\w-]{22})/.exec(raw);
      if (!m) return { error: '请输入 UC 开头的 24 位频道 ID（可从频道页面源码或 RSS 链接中找到）。' };
      return { type: 'youtube', channel_id: m[1], url: 'https://www.youtube.com/feeds/videos.xml?channel_id=' + m[1] };
    }
    if (!/^https?:\/\//i.test(raw)) return { error: '请输入以 http(s):// 开头的 RSS 链接。' };
    return { type: 'rss', url: raw };
  }
  function testAdd() {
    var p = parseAddInput();
    var msg = $('#addMsg');
    if (p.error) { msg.textContent = p.error; return; }
    if (!(location.protocol === 'http:' || location.protocol === 'https:') || typeof fetch !== 'function') {
      msg.textContent = '当前为 file:// 离线打开，浏览器无法跨域测试；添加后可导出 sources.json，由 ./update_local.sh 验证抓取。';
      return;
    }
    msg.textContent = '测试中…';
    fetch(p.url, { cache: 'no-store' }).then(function (r) {
      if (!r.ok) throw new Error('HTTP ' + r.status);
      return r.text();
    }).then(function (t) {
      var n = (t.match(/<item[\s>]|<entry[\s>]/g) || []).length;
      var title = (/<title>([^<]*)<\/title>/.exec(t) || [])[1] || '';
      msg.textContent = n ? '可用：解析到 ' + n + ' 条' + (title ? '，标题「' + title + '」' : '') : '返回内容中没有找到条目，请检查链接。';
    }).catch(function (e) {
      msg.textContent = '浏览器端测试失败（' + e.message + '，可能是跨域限制）。可先添加并导出 sources.json，再运行 ./update_local.sh 验证。';
    });
  }
  function exportSources() {
    var d = state.data;
    var cfg = { site: d.site || {}, categories: d.categories.map(function (c) { return { id: c.id, name: c.name, short: c.short }; }), youtube_tracks: d.youtube_tracks, sources: [] };
    // 以原始 sources.json 为准（若可通过 HTTP 读取），否则由数据中的 sources 重建
    var build = function (base) {
      var out = base ? JSON.parse(JSON.stringify(base)) : cfg;
      out.sources.forEach(function (s) { if (state.muted[s.id]) s.enabled = false; });
      state.custom.forEach(function (c) {
        if (out.sources.some(function (s) { return s.id === c.id; })) return;
        out.sources.push(c);
      });
      return JSON.stringify(out, null, 2) + '\n';
    };
    var isHttp = location.protocol === 'http:' || location.protocol === 'https:';
    if (isHttp && typeof fetch === 'function') {
      return fetch('../sources.json', { cache: 'no-store' }).then(function (r) { return r.ok ? r.json() : null; }).catch(function () { return null; }).then(build);
    }
    // file:// 下无法读取 sources.json，用已加载数据重建（保留字段）
    cfg.sources = d.sources.map(function (s) {
      var o = { id: s.id, name: s.name, category: s.category, type: s.type, url: s.url, weight: s.weight, language: s.language, enabled: true };
      if (s.track) { o.track = s.track; o.channel_id = s.channel_id; o.tagline = s.tagline; }
      return o;
    });
    return Promise.resolve(build(null));
  }
  function download(name, text) {
    var blob = new Blob([text], { type: 'application/json;charset=utf-8' });
    var a = document.createElement('a');
    a.href = URL.createObjectURL(blob); a.download = name;
    document.body.appendChild(a); a.click();
    setTimeout(function () { URL.revokeObjectURL(a.href); a.remove(); }, 500);
  }

  // ---------------------------------------------------------------- backup
  function exportBackup() {
    var payload = { app: 'tongshi-tube', version: 1, exported_at: new Date().toISOString(), favorites: state.fav, read: state.read, later: state.later, muted: state.muted, custom: state.custom };
    download('tongshi-backup-' + fmtSH(Date.now(), true).replace(/[: ]/g, '-') + '.json', JSON.stringify(payload, null, 2));
    toast('已导出备份');
  }
  function importBackup(file) {
    var reader = new FileReader();
    reader.onload = function () {
      try {
        var p = JSON.parse(reader.result);
        if (!p || typeof p !== 'object') throw new Error('格式错误');
        ['favorites', 'read', 'later'].forEach(function (k) {
          if (p[k] && typeof p[k] === 'object') {
            var target = k === 'favorites' ? 'fav' : k;
            state[target] = Object.assign({}, state[target], p[k]);
            save(LS[target], state[target]);
          }
        });
        if (p.muted && typeof p.muted === 'object') { state.muted = Object.assign({}, state.muted, p.muted); save(LS.muted, state.muted); }
        if (Array.isArray(p.custom)) {
          p.custom.forEach(function (c) { if (!state.custom.some(function (x) { return x.id === c.id; })) state.custom.push(c); });
          save(LS.custom, state.custom);
        }
        updateCounts(); rerender();
        toast('备份已导入');
      } catch (e) { toast('导入失败：文件格式不正确'); }
    };
    reader.readAsText(file);
  }

  // ---------------------------------------------------------------- theme
  function toggleTheme() {
    var cur = document.documentElement.getAttribute('data-theme') === 'light' ? 'light' : 'dark';
    var next = cur === 'light' ? 'dark' : 'light';
    document.documentElement.setAttribute('data-theme', next);
    try { localStorage.setItem(LS.theme, next); } catch (e) { /* ignore */ }
  }

  // ---------------------------------------------------------------- events
  function closeOverlays() {
    if (!$('#playerModal').hidden) closePlayer();
    if (!$('#tvModal').hidden) closeTV();
    $('#sourceDrawer').hidden = true;
  }

  function bindEvents() {
    $('#viewNav').addEventListener('click', function (e) {
      var b = e.target.closest('.view-btn'); if (b) setView(b.dataset.view);
    });
    $('#btnTheme').addEventListener('click', toggleTheme);
    $('#btnSources').addEventListener('click', function () { renderSources(); renderHealth(); fillAddCat(); $('#sourceDrawer').hidden = false; });
    if ($('#healthPill')) $('#healthPill').addEventListener('click', function () { renderSources(); renderHealth(); fillAddCat(); $('#sourceDrawer').hidden = false; });

    document.addEventListener('click', function (e) {
      if (e.target.closest('[data-close]')) { closeOverlays(); return; }
      var play = e.target.closest('[data-play]');
      if (play) { e.preventDefault(); openPlayer(play.dataset.play); return; }
      var open = e.target.closest('[data-open]');
      if (open) { markRead(open.dataset.open, true); setTimeout(rerender, 300); return; }
      var cb = e.target.closest('[data-cluster]');
      if (cb) {
        e.preventDefault();
        var cid = cb.dataset.cluster;
        state.clusterOpen[cid] = !state.clusterOpen[cid];
        cb.setAttribute('aria-expanded', String(!!state.clusterOpen[cid]));
        var ul = document.querySelector('[data-cluster-list="' + cid + '"]');
        if (ul) ul.hidden = !state.clusterOpen[cid];
        return;
      }
      var act = e.target.closest('[data-act]');
      if (act) {
        e.preventDefault();
        var id = act.dataset.id, a = act.dataset.act;
        if (a === 'fav') toggleStore('fav', id);
        else if (a === 'later') toggleStore('later', id);
        else if (a === 'read') { if (state.read[id]) markRead(id, false); else markRead(id, true); }
        if (state.player && state.player.id === id) $('#playerActions').innerHTML = playerActionsHtml(state.player);
        if (state.tv.current && state.tv.current.id === id) updateTvButtons();
        // 局部刷新按钮状态，避免列表跳动
        $$('[data-act][data-id="' + id + '"]').forEach(function (b) {
          var inModal = !!b.closest('.modal');
          if (inModal) return;
          var tmp = document.createElement('div');
          tmp.innerHTML = actionButtons(state.index[id] || { id: id }, b.classList.contains('btn-sm'));
          var nb = $$('[data-act="' + b.dataset.act + '"]', tmp)[0];
          if (nb) { b.className = nb.className; b.textContent = nb.textContent; }
        });
        var row = act.closest('.news-item'); if (row && state.index[id]) row.classList.toggle('is-read', !!state.read[id]);
        var card = act.closest('.video-card'); if (card) card.classList.toggle('is-watched', !!state.read[id]);
        if (state.view in LIB) renderLibrary();
        return;
      }
      var mute = e.target.closest('[data-mute]');
      if (mute) {
        var sid = mute.dataset.mute;
        if (state.muted[sid]) delete state.muted[sid]; else state.muted[sid] = true;
        save(LS.muted, state.muted); renderSources(); rerender(); return;
      }
      var rm = e.target.closest('[data-remove-custom]');
      if (rm) {
        state.custom = state.custom.filter(function (c) { return c.id !== rm.dataset.removeCustom; });
        save(LS.custom, state.custom); renderSources(); return;
      }
    });

    // news filters
    $('#newsWindow').addEventListener('click', function (e) { var b = e.target.closest('button'); if (!b) return; state.news.window = b.dataset.window; state.news.limit = PAGE; savePrefs(); renderNews(); });
    $('#newsCats').addEventListener('click', function (e) { var b = e.target.closest('.cat-tab'); if (!b) return; state.news.cat = b.dataset.cat; state.news.limit = PAGE; renderNews(); });
    $('#paperTopics').addEventListener('click', function (e) {
      var b = e.target.closest('[data-ptopic]'); if (!b) return;
      state.papers.topic = b.dataset.ptopic; renderPapers();
    });
    $('#paperSearch').addEventListener('input', function (e) {
      state.papers.q = e.target.value; renderPapers();
    });
    $('#macroSub').addEventListener('click', function (e) {
      var b = e.target.closest('[data-sub]'); if (!b) return;
      state.macro.sub = b.dataset.sub; renderMacro();
    });
    $('#macroTickers').addEventListener('click', function (e) {
      var b = e.target.closest('[data-ticker]'); if (!b) return;
      state.macro.ticker = b.dataset.ticker; renderMacro();
    });
    $('#cninfoEvents').addEventListener('click', function (e) {
      var b = e.target.closest('[data-cev]'); if (!b) return;
      state.cninfo.event = b.dataset.cev; renderMacro();
    });
    $('#cninfoSearch').addEventListener('input', debounce(function (e) { state.cninfo.q = e.target.value.trim(); renderMacro(); }, 120));
    $('#dirBoards').addEventListener('click', function (e) {
      var b = e.target.closest('[data-dboard]'); if (!b) return;
      state.dir.board = b.dataset.dboard; state.dir.limit = DIR_PAGE; renderDirectory();
    });
    $('#dirSectors').addEventListener('click', function (e) {
      var b = e.target.closest('[data-dsector]'); if (!b) return;
      state.dir.sector = b.dataset.dsector; state.dir.limit = DIR_PAGE; renderDirectory();
    });
    $('#dirLayers').addEventListener('click', function (e) {
      var b = e.target.closest('[data-dlayer]'); if (!b) return;
      state.dir.layer = b.dataset.dlayer; state.dir.limit = DIR_PAGE; renderDirectory();
    });
    $('#dirSearch').addEventListener('input', debounce(function (e) { state.dir.q = e.target.value.trim(); state.dir.limit = DIR_PAGE; renderDirectory(); }, 120));
    $('#dirAtlasOnly').addEventListener('change', function (e) { state.dir.atlasOnly = e.target.checked; state.dir.limit = DIR_PAGE; renderDirectory(); });
    $('#macroContent').addEventListener('click', function (e) {
      var b = e.target.closest('#dirMore'); if (!b) return;
      state.dir.limit += DIR_PAGE; renderDirectory();
    });
    $('#newsSearch').addEventListener('input', debounce(function (e) { state.news.q = e.target.value.trim(); state.news.limit = PAGE; renderNews(); }, 150));
    $('#newsSource').addEventListener('change', function (e) { state.news.source = e.target.value; state.news.limit = PAGE; renderNews(); });
    $('#newsSort').addEventListener('change', function (e) { state.news.sort = e.target.value; savePrefs(); renderNews(); });
    $('#newsHideRead').addEventListener('change', function (e) { state.news.hideRead = e.target.checked; savePrefs(); renderNews(); });
    $('#newsMore').addEventListener('click', function () { state.news.limit += PAGE; renderNews(); });

    // youtube filters
    $('#ytWindow').addEventListener('click', function (e) { var b = e.target.closest('button'); if (!b) return; state.yt.window = b.dataset.window; state.yt.limit = PAGE; savePrefs(); renderYouTube(); });
    $('#ytTracks').addEventListener('click', function (e) { var b = e.target.closest('.cat-tab'); if (!b) return; state.yt.track = b.dataset.track; state.yt.limit = PAGE; renderYouTube(); });
    $('#ytSearch').addEventListener('input', debounce(function (e) { state.yt.q = e.target.value.trim(); state.yt.limit = PAGE; renderYouTube(); }, 150));
    $('#ytChannel').addEventListener('change', function (e) { state.yt.channel = e.target.value; state.yt.limit = PAGE; renderYouTube(); });
    $('#ytDuration').addEventListener('change', function (e) { state.yt.duration = e.target.value; state.yt.limit = PAGE; savePrefs(); renderYouTube(); });
    $('#ytHideWatched').addEventListener('change', function (e) { state.yt.hideWatched = e.target.checked; savePrefs(); renderYouTube(); });
    $('#ytHideShorts').addEventListener('change', function (e) { state.yt.hideShorts = e.target.checked; savePrefs(); renderYouTube(); });
    $('#ytMore').addEventListener('click', function () { state.yt.limit += PAGE; renderYouTube(); });
    $('#btnTV').addEventListener('click', openTV);

    // TV controls
    $('#tvNext').addEventListener('click', tvNext);
    $('#tvWatchedNext').addEventListener('click', function () { if (state.tv.current) markRead(state.tv.current.id, true); tvNext(); });
    if ($('#tvToggleWatched')) $('#tvToggleWatched').addEventListener('click', function () {
      var v = state.tv.current; if (!v) return;
      markRead(v.id, !state.read[v.id]); updateTvButtons();
    });
    $('#tvFav').addEventListener('click', function () { if (state.tv.current) { toggleStore('fav', state.tv.current.id); updateTvButtons(); } });
    $('#tvLater').addEventListener('click', function () { if (state.tv.current) { toggleStore('later', state.tv.current.id); updateTvButtons(); } });
    $('#tvAllSite').addEventListener('change', function () { tvNext(); });

    // library
    $('#btnExport').addEventListener('click', exportBackup);
    $('#btnImport').addEventListener('click', function () { $('#importFile').click(); });
    $('#importFile').addEventListener('change', function (e) { if (e.target.files[0]) importBackup(e.target.files[0]); e.target.value = ''; });

    // sources drawer
    $('#addType').addEventListener('change', fillAddCat);
    $('#btnTestAdd').addEventListener('click', testAdd);
    $('#addForm').addEventListener('submit', function (e) {
      e.preventDefault();
      var p = parseAddInput();
      var msg = $('#addMsg');
      if (p.error) { msg.textContent = p.error; return; }
      var name = $('#addName').value.trim();
      var cat = $('#addCat').value;
      var entry;
      if (p.type === 'youtube') {
        if (state.data.sources.some(function (s) { return s.channel_id === p.channel_id; })) { msg.textContent = '该频道已在列表中。'; return; }
        entry = { id: 'yt_' + p.channel_id, name: name, category: 'youtube', track: cat, type: 'youtube', channel_id: p.channel_id, url: p.url, weight: 1.0, language: 'zh', tagline: '自定义频道', max_items: 15, enabled: true };
      } else {
        var slug = name.toLowerCase().replace(/[^\w\u4e00-\u9fff]+/g, '_').replace(/^_|_$/g, '') || 'custom';
        entry = { id: 'custom_' + slug + '_' + Date.now().toString(36), name: name, category: cat, type: 'rss', url: p.url, weight: 1.0, language: 'zh', max_items: 20, enabled: true };
      }
      state.custom.push(entry);
      save(LS.custom, state.custom);
      msg.textContent = '已添加「' + name + '」。导出 sources.json 替换项目文件后，运行 ./update_local.sh 即可抓取。';
      $('#addForm').reset(); fillAddCat(); renderSources();
    });
    $('#btnCopySources').addEventListener('click', function () {
      exportSources().then(function (text) {
        if (navigator.clipboard && navigator.clipboard.writeText) {
          navigator.clipboard.writeText(text).then(function () { toast('已复制 sources.json'); }, function () { download('sources.json', text); });
        } else { download('sources.json', text); }
      });
    });
    $('#btnDownloadSources').addEventListener('click', function () { exportSources().then(function (text) { download('sources.json', text); }); });
    $('#btnResetLocal').addEventListener('click', function () {
      state.muted = {}; state.custom = []; save(LS.muted, state.muted); save(LS.custom, state.custom); renderSources(); rerender(); toast('已清除本地信源调整');
    });

    // keyboard
    document.addEventListener('keydown', function (e) {
      var tag = (e.target && e.target.tagName || '').toLowerCase();
      var typing = tag === 'input' || tag === 'select' || tag === 'textarea';
      if (e.key === 'Escape') { closeOverlays(); return; }
      if ($('#tvModal').hidden || typing) return;
      var k = e.key;
      if (k === ' ' || k === 'Spacebar' || k === 'n' || k === 'N') { e.preventDefault(); tvNext(); }
      else if (k === 'w' || k === 'W') { e.preventDefault(); if (state.tv.current) markRead(state.tv.current.id, true); tvNext(); }
      else if (k === 'f' || k === 'F') { if (state.tv.current) { toggleStore('fav', state.tv.current.id); updateTvButtons(); } }
      else if (k === 'l' || k === 'L') { if (state.tv.current) { toggleStore('later', state.tv.current.id); updateTvButtons(); } }
    });
  }

  function syncControls() {
    $('#newsSort').value = state.news.sort;
    $('#newsHideRead').checked = !!state.news.hideRead;
    $('#ytDuration').value = state.yt.duration;
    $('#ytHideWatched').checked = !!state.yt.hideWatched;
    $('#ytHideShorts').checked = !!state.yt.hideShorts;
  }

  function init() {
    loadData().then(function (d) {
      if (!d) {
        $('#newsList').innerHTML = '<div class="empty">未找到数据。请先在项目根目录运行 <code>./update_local.sh</code> 生成 site/feeds-data.js。</div>';
        return;
      }
      state.data = normalizeData(d);
      $('#updatedAt').textContent = '更新于 ' + (d.updated_at_shanghai || '') + ' (UTC+8)';
      var st = d.stats || {};
      $('#footerStats').textContent = '信源 ' + (st.source_ok != null ? st.source_ok + '/' + st.source_count : '') + ' · 条目 ' + (st.item_count || d.items.length) + ' · 视频 ' + (st.video_count || d.videos.length);
      bindEvents();
      syncControls();
      renderHealth();
      updateCounts();
      var h = (location.hash || '').replace('#', '');
      setView(h === 'youtube' || h === 'weekly' || h === 'papers' || h === 'macro' || h in LIB ? h : 'news');
    });
  }

  if (document.readyState === 'loading') document.addEventListener('DOMContentLoaded', init); else init();
})();
