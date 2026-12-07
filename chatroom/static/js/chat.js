/* ============================================================================
   聊天室前端逻辑
   · 每 2 秒轮询最近消息（真实项目里应换 WebSocket / SSE，这里够用且便于观察热窗口）
   · 历史翻页走 /api/history 游标分页，不重不漏
   ============================================================================ */
(function () {
  'use strict';

  const app = document.querySelector('.app');
  const ME = app.dataset.nick;
  const MAX_LEN = parseInt(app.dataset.maxLen, 10);
  const PAGE_SIZE = parseInt(app.dataset.pageSize, 10);

  const $msgList = document.getElementById('messages');
  const $input = document.getElementById('input');
  const $send = document.getElementById('btnSend');
  const $counter = document.getElementById('counter');
  const $toast = document.getElementById('toast');
  const $onlineCount = document.getElementById('onlineCount');
  const $onlineList = document.getElementById('onlineList');
  const $hotTotal = document.getElementById('hotTotal');
  const $banner = document.getElementById('degradedBanner');
  const $statusText = document.getElementById('statusText');
  const $statusDot = document.getElementById('statusDot');
  const $btnHistory = document.getElementById('btnHistory');

  const state = {
    msgs: [],          // 时间正序
    ids: new Set(),
    cursor: null,      // 历史游标（MySQL 的 id）
    hasMore: true,
    lastCount: 0,
    sending: false,
    cooling: 0,
    degraded: false,
  };

  // ------------------------------ 工具 ------------------------------
  function pad(n) { return n < 10 ? '0' + n : '' + n; }

  function fmtTime(ms) {
    const d = new Date(ms);
    return pad(d.getHours()) + ':' + pad(d.getMinutes());
  }

  let toastTimer = null;
  function toast(text, isErr) {
    $toast.textContent = text;
    $toast.classList.toggle('err', !!isErr);
    $toast.classList.add('show');
    clearTimeout(toastTimer);
    toastTimer = setTimeout(() => $toast.classList.remove('show'), 2600);
  }

  function nearBottom() {
    return $msgList.scrollHeight - $msgList.scrollTop - $msgList.clientHeight < 90;
  }

  function scrollBottom() {
    $msgList.scrollTop = $msgList.scrollHeight;
  }

  function handleUnauthorized(res) {
    if (res.status === 401) {
      window.location.href = '/login';
      return true;
    }
    return false;
  }

  // ------------------------------ 渲染 ------------------------------
  function render() {
    const stick = nearBottom();
    const prevH = $msgList.scrollHeight;
    const prevTop = $msgList.scrollTop;

    if (!state.msgs.length) {
      $msgList.innerHTML = '<div class="empty">还没有人说话，来发第一条吧。</div>';
      return;
    }

    const frag = document.createDocumentFragment();
    let lastDay = '';
    state.msgs.forEach(function (m) {
      const d = new Date(m.sent_ms);
      const day = d.getFullYear() + '-' + pad(d.getMonth() + 1) + '-' + pad(d.getDate());
      if (day !== lastDay) {
        lastDay = day;
        const dv = document.createElement('div');
        dv.className = 'divider';
        dv.innerHTML = '<span>' + day + '</span>';
        frag.appendChild(dv);
      }

      const mine = m.nickname === ME;
      const wrap = document.createElement('div');
      wrap.className = 'msg' + (mine ? ' mine' : '');
      wrap.dataset.id = m.msg_id;

      const initial = (m.nickname || '?').slice(0, 1).toUpperCase();
      wrap.innerHTML =
        '<div class="avatar mini" style="width:32px;height:32px;border-radius:10px;font-size:13px;' +
          'background:' + (mine ? 'linear-gradient(135deg,#eef0ff,#e7e4ff)' : '#f4f5fa') + ';' +
          'color:' + (mine ? '#4f46e5' : '#8b90a3') + ';display:grid;place-items:center;font-weight:700;' +
          'flex:none;">' + initial + '</div>' +
        '<div class="body">' +
          '<div class="meta"><span class="who">' + esc(m.nickname) + '</span>' +
            '<span>' + fmtTime(m.sent_ms) + '</span></div>' +
          '<div class="bubble">' + esc(m.content) + '</div>' +
        '</div>';

      frag.appendChild(wrap);
    });

    $msgList.innerHTML = '';
    $msgList.appendChild(frag);

    if (stick) {
      scrollBottom();
    } else {
      // 保持可视位置不跳（加载历史时）
      $msgList.scrollTop = $msgList.scrollHeight - prevH + prevTop;
    }
  }

  function esc(s) {
    return String(s == null ? '' : s)
      .replace(/&/g, '&amp;').replace(/</g, '&lt;').replace(/>/g, '&gt;')
      .replace(/"/g, '&quot;').replace(/'/g, '&#39;');
  }

  function renderOnline(list, count) {
    $onlineCount.textContent = count;
    if (!list) return;
    $onlineList.innerHTML = list.map(function (n) {
      const cls = n === ME ? ' class="is-me"' : '';
      return '<li' + cls + '><span class="mini">' + esc(n.slice(0, 1)) + '</span>' +
             '<span>' + esc(n) + (n === ME ? '（我）' : '') + '</span></li>';
    }).join('');
  }

  function setDegraded(on) {
    state.degraded = on;
    $banner.hidden = !on;
    $statusDot.classList.toggle('off', on);
    $statusText.textContent = on ? '持久层降级' : '已连接';
  }

  // ------------------------------ 拉取消息 ------------------------------
  function mergeMessages(incoming, mode) {
    let added = 0;
    const list = mode === 'prepend' ? incoming.slice() : incoming;
    list.forEach(function (m) {
      if (state.ids.has(m.msg_id)) return;
      state.ids.add(m.msg_id);
      state.msgs.push(m);
      added++;
    });
    if (mode === 'prepend') {
      state.msgs.sort(function (a, b) { return a.sent_ms - b.sent_ms; });
    }
    return added;
  }

  async function poll() {
    try {
      const res = await fetch('/api/messages?limit=' + PAGE_SIZE, { credentials: 'same-origin' });
      if (handleUnauthorized(res)) return;
      const data = await res.json();
      if (!data.ok) return;
      setDegraded(!!data.degraded);
      $hotTotal.textContent = data.hot_total;
      renderOnline(data.online_list, data.online);
      const added = mergeMessages(data.messages);
      if (added) render();
      else if (!state.msgs.length) render();
    } catch (e) {
      setDegraded(true);
    }
  }

  // ------------------------------ 历史翻页 ------------------------------
  async function loadHistory() {
    if (!state.hasMore) {
      toast('已经到最早一条了');
      return;
    }
    $btnHistory.disabled = true;
    try {
      let guard = 0;
      while (guard++ < 4) {
        let url = '/api/history?limit=' + PAGE_SIZE;
        if (state.cursor) url += '&before_id=' + state.cursor;
        const res = await fetch(url, { credentials: 'same-origin' });
        if (handleUnauthorized(res)) return;
        const data = await res.json();
        if (!data.ok) {
          toast(data.error || '历史消息暂不可用', true);
          return;
        }
        state.cursor = data.next_cursor;
        state.hasMore = data.has_more;
        const added = mergeMessages(data.messages, 'prepend');
        if (added) { render(); break; }
        if (!state.hasMore) { toast('已经到最早一条了'); break; }
      }
      if (!state.hasMore) toast('已经到最早一条了');
    } catch (e) {
      toast('历史消息请求失败', true);
    } finally {
      $btnHistory.disabled = false;
    }
  }

  // ------------------------------ 发送 ------------------------------
  function updateCounter() {
    const n = $input.value.length;
    $counter.textContent = n + '/' + MAX_LEN;
    $counter.classList.toggle('over', n > MAX_LEN);
  }

  async function send() {
    const content = $input.value.trim();
    if (!content) return;
    if (content.length > MAX_LEN) {
      toast('单条消息不能超过 ' + MAX_LEN + ' 字', true);
      return;
    }
    if (state.cooling > 0) {
      toast('相同内容冷却中，还需 ' + state.cooling + ' 秒', true);
      return;
    }
    $send.disabled = true;
    try {
      const res = await fetch('/api/messages', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        credentials: 'same-origin',
        body: JSON.stringify({ content: content }),
      });
      if (handleUnauthorized(res)) return;
      const data = await res.json();
      if (!data.ok) {
        if (data.retry_after) startCooldown(data.retry_after);
        toast(data.error || '发送失败', true);
        return;
      }
      $input.value = '';
      updateCounter();
      resize();
      mergeMessages([data.message]);
      render();
      scrollBottom();
    } catch (e) {
      toast('网络异常，发送失败', true);
    } finally {
      $send.disabled = false;
    }
  }

  function startCooldown(sec) {
    state.cooling = sec;
    const tick = function () {
      if (state.cooling <= 0) {
        $send.textContent = '发送';
        return;
      }
      $send.textContent = '冷却 ' + state.cooling + 's';
      state.cooling--;
      setTimeout(tick, 1000);
    };
    tick();
  }

  // ------------------------------ 事件绑定 ------------------------------
  function resize() {
    $input.style.height = 'auto';
    $input.style.height = Math.min($input.scrollHeight, 120) + 'px';
  }

  $input.addEventListener('input', function () { updateCounter(); resize(); });
  $input.addEventListener('keydown', function (e) {
    if (e.key === 'Enter' && !e.shiftKey) {
      e.preventDefault();
      send();
    }
  });
  $send.addEventListener('click', send);
  $btnHistory.addEventListener('click', loadHistory);

  // 心跳：即使不发消息，也让活跃时间保持新鲜
  setInterval(function () {
    fetch('/api/ping', { method: 'POST', credentials: 'same-origin' })
      .then(function (r) { return r.ok ? r.json() : null; })
      .then(function (d) { if (d && d.ok) setDegraded(!!d.degraded); })
      .catch(function () {});
  }, 60000);

  // 启动
  updateCounter();
  poll().then(scrollBottom);
  setInterval(poll, 2000);
})();
