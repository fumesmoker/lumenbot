// LumenBot dashboard
const $ = (s) => document.querySelector(s);
const esc = (v) => String(v ?? '').replace(/[&<>"']/g, (c) => ({'&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;'}[c]));
const state = { me: null, guild: null, data: null, recentTab: 'lol', lbTab: 'lol', gameTab: 'server' };

async function api(path, body) {
  const opts = body ? { method: 'POST', headers: { 'Content-Type': 'application/json', 'X-LumenBot': '1' }, body: JSON.stringify(body) } : {};
  const r = await fetch(path, opts);
  if (r.status === 401) { location.href = '/signup'; throw new Error('signed out'); }
  const j = await r.json().catch(() => ({}));
  if (!r.ok) throw new Error(j.error || 'Something went wrong.');
  return j;
}

function toast(text, ok = true) {
  const t = $('#toast');
  t.textContent = text;
  t.className = 'toast show ' + (ok ? 'ok' : 'bad');
  clearTimeout(t._h);
  t._h = setTimeout(() => (t.className = 'toast'), 3200);
}

function ago(ts) {
  const s = Math.floor(Date.now() / 1000) - ts;
  if (s < 3600) return Math.max(1, Math.floor(s / 60)) + 'm ago';
  if (s < 86400) return Math.floor(s / 3600) + 'h ago';
  return Math.floor(s / 86400) + 'd ago';
}

const initials = (n) => esc((n || '?').split(/\s+/).map((w) => w[0]).join('').slice(0, 2).toUpperCase());
const gicon = (g) => g.icon ? `<img src="${esc(g.icon)}" alt="">` : initials(g.name);
const signed = (n, unit) => n > 0 ? `<span class="up">▲ +${n} ${unit}</span>` : n < 0 ? `<span class="down">▼ ${n} ${unit}</span>` : `<span class="muted">• 0 ${unit}</span>`;

async function boot() {
  try { state.me = await api('/api/me'); } catch { return; }
  const u = state.me.user;
  $('#user').innerHTML = `<img src="${esc(u.avatar)}" alt=""><span>${esc(u.name)}</span><span class="coinpill" title="Your LumenBot wallet">🪙 ${Number(state.me.wallet.coins).toLocaleString()}</span>`;
  $('#invite').href = state.me.invite_url;
  $('#botcount').textContent = `LumenBot is in ${Number(state.me.bot_servers).toLocaleString()} server${state.me.bot_servers === 1 ? '' : 's'}`;
  renderServers();
  const q = new URLSearchParams(location.search);
  if (q.has('twitch')) return;
  const wanted = q.get('server');
  const first = state.me.guilds.find((g) => g.id === wanted) || state.me.guilds[0];
  if (first) openGuild(first.id);
  else $('#main').innerHTML = `<div class="empty"><div class="logo-mark"></div><h2>No servers yet</h2>
      <p>LumenBot isn’t in any of your servers yet. Add it to a server, then refresh your list.</p>
      <div class="cta-row" style="margin:0"><a class="btn btn-gold" href="${esc(state.me.invite_url)}" target="_blank" rel="noopener">Add to Discord</a>
      <a class="btn btn-ghost" href="/login">Refresh list</a></div></div>`;
}

function renderServers() {
  const list = state.me.guilds;
  $('#servers').innerHTML = list.length ? list.map((g) => `
    <div class="srv ${state.guild === g.id ? 'on' : ''}" data-id="${esc(g.id)}">
      <div class="gi">${gicon(g)}</div>
      <div>${esc(g.name)}${g.manage ? '<small>ADMIN</small>' : ''}</div>
    </div>`).join('') : '<p class="muted" style="padding:0 10px;font-size:14px">No servers with LumenBot yet.</p>';
  document.querySelectorAll('#servers .srv').forEach((el) => el.addEventListener('click', () => openGuild(el.dataset.id)));
}

async function openGuild(id) {
  state.guild = id; state.view = 'guild';
  document.querySelectorAll('#twside .srv.on').forEach((el) => el.classList.remove('on'));
  renderServers();
  history.replaceState(null, '', '/dashboard?server=' + id);
  try {
    state.data = await api('/api/guild/' + id);
    render();
  } catch (e) {
    $('#main').innerHTML = `<div class="empty"><h2>Couldn’t load this server</h2><p>${esc(e.message)}</p></div>`;
  }
}

function linkForm(game, label) {
  const regions = state.me.regions[game];
  const opts = (game === 'val' ? '<option value="">Auto</option>' : '') +
    regions.map((r) => `<option value="${esc(r)}" ${r === 'euw1' ? 'selected' : ''}>${esc(r.toUpperCase())}</option>`).join('');
  return `<form class="form" data-link="${game}">
      <label class="l">Riot ID</label>
      <div class="row"><input class="in" name="riot_id" placeholder="${game === 'lol' ? 'Faker#KR1' : 'TenZ#0505'}" required maxlength="40" autocomplete="off">
      <select class="in" name="region">${opts}</select></div>
      <button class="btn btn-gold" type="submit">${label}</button>
    </form>`;
}

function verifyPanel(game, v) {
  return `<div class="verify" data-verify="${game}">
    <p><b>One quick check.</b> To prove <b>${esc(v.name)}#${esc(v.tag)}</b> is yours, set your League profile icon to
      <b>any one</b> of these free starter icons, then press Verify.</p>
    <div class="vicons">${v.icons.map((i, n) => `<figure><img src="${esc(i.url)}" alt="Icon option ${n + 1}" width="72" height="72"><figcaption>Option ${n + 1}</figcaption></figure>`).join('')}</div>
    <p class="vhint">In the League client: click your profile icon at the top right, pick one of these, then close the window.
      It can take a few seconds to update. You have ${v.minutes} minutes, and you can switch back afterwards.</p>
    <div class="vbtns"><button class="btn btn-gold" type="button" data-vok>Verify</button><button class="btn btn-ghost" type="button" data-vcancel>Cancel</button></div>
  </div>`;
}

function bindVerify(panel) {
  const ok = panel.querySelector('[data-vok]');
  ok.addEventListener('click', async () => {
    ok.disabled = true; ok.textContent = 'Checking…';
    try {
      const r = await api(`/api/guild/${state.guild}/link/verify`, { game: panel.dataset.verify });
      toast(`Verified! ${r.name}#${r.tag} is linked. Imported ${r.imported} recent games.`);
      await openGuild(state.guild);
    } catch (err) { toast(err.message, false); ok.disabled = false; ok.textContent = 'Verify'; }
  });
  panel.querySelector('[data-vcancel]').addEventListener('click', () => openGuild(state.guild));
}

// Accounts this person already linked (and proved) in another server: link here in one click.
function knownAccounts(game) {
  const list = (state.data.known || {})[game] || [];
  const full = ((state.data.linked || {})[game] || []).length >= (state.data.max_accounts || 5);
  if (!list.length || full) return '';
  return `<div class="known"><div class="alts-h">From your other servers</div>${list.map((a) => `<div class="alt">
      <div><b>${esc(a.name)}</b><span class="muted">#${esc(a.tag)} · ${esc(a.region.toUpperCase())} · already verified</span></div>
      <div class="alt-act"><button class="btn btn-gold btn-sm" data-known="${game}" data-puuid="${esc(a.puuid)}">Link here</button></div></div>`).join('')}</div>`;
}

function otherAccounts(game) {
  const all = (state.data.linked || {})[game] || [];
  const others = all.filter((a) => !a.main);
  const rows = others.map((a) => `<div class="alt"><div><b>${esc(a.name)}</b><span class="muted">#${esc(a.tag)} · ${esc(a.region.toUpperCase())} · ${esc(a.rank)}</span></div>
      <div class="alt-act"><button class="btn btn-ghost btn-sm" data-main="${game}" data-puuid="${esc(a.puuid)}">⭐ Make main</button>
      <button class="iconbtn" title="Unlink" aria-label="Unlink ${esc(a.name)}" data-unlink="${game}" data-puuid="${esc(a.puuid)}">✕</button></div></div>`).join('');
  const full = all.length >= (state.data.max_accounts || 5);
  return `<div class="alts">${others.length ? `<div class="alts-h">Other accounts</div>${rows}` : ''}${knownAccounts(game)}
    ${full ? `<p class="muted" style="font-size:13px;margin:10px 0 0">You’ve linked the maximum of ${state.data.max_accounts} accounts.</p>`
      : `<details class="addalt"><summary>＋ Link another account</summary>${linkForm(game, 'Add account')}</details>`}</div>`;
}

function accountCard(game, acc) {
  const tag = `<span class="gtag ${game}">${game === 'lol' ? 'LEAGUE' : 'VALORANT'}</span>`;
  const title = game === 'lol' ? 'League of Legends' : 'Valorant';
  if (!acc) {
    return `<div class="card"><div class="head"><h3>${tag}${title}</h3></div>
      <p class="empty-hint">Link your account to start tracking games, LP and stats in this server.</p>
      ${knownAccounts(game)}${linkForm(game, 'Link account')}</div>`;
  }
  const main = ((state.data.linked || {})[game] || []).find((a) => a.main);
  const several = ((state.data.linked || {})[game] || []).length > 1;
  const w = acc.week;
  const emb = acc.rank_icon ? `<img class="emb" src="${esc(acc.rank_icon)}" alt="">` : '<div class="emb none"></div>';
  return `<div class="card"><div class="head"><h3>${tag}${title}</h3><span class="muted" style="font-size:13px">Last 7 days</span></div>
    <div class="acct">${emb}<div>
      <div class="rid">${esc(acc.name)}<span>#${esc(acc.tag)}</span>${several ? '<span class="mainbadge">⭐ Main</span>' : ''}</div>
      <div class="rk">${esc(acc.rank)}</div><div class="reg">${esc(acc.region.toUpperCase())}</div></div></div>
    <div class="tiles">
      <div class="tile"><small>Games</small><b>${w.games}</b></div>
      <div class="tile"><small>Winrate</small><b>${w.games ? w.winrate + '%' : '—'}</b></div>
      <div class="tile"><small>KDA</small><b>${esc(w.kda)}</b></div>
      <div class="tile"><small>Net ${acc.unit}</small><b>${signed(w.net, acc.unit)}</b></div>
    </div>
    <div class="actions"><button class="btn btn-danger btn-sm" data-unlink="${game}" data-puuid="${esc(main ? main.puuid : '')}">Unlink</button></div>
    ${otherAccounts(game)}</div>`;
}

function recentCard() {
  const acc = state.data.accounts[state.recentTab];
  const unit = state.recentTab === 'lol' ? 'LP' : 'RR';
  let body;
  if (!acc) body = '<p class="muted">Link this game’s account to see your recent games here.</p>';
  else if (!acc.recent.length) body = '<p class="muted">No games tracked yet. Go play one!</p>';
  else body = '<div class="list">' + acc.recent.map((g) => {
    const cls = g.win === 1 ? 'w' : g.win === 0 ? 'l' : 'd';
    const res = g.win === 1 ? '<span class="up">Victory</span>' : g.win === 0 ? '<span class="down">Defeat</span>' : '<span class="muted">Draw</span>';
    const ratio = g.d ? ((g.k + g.a) / g.d).toFixed(2) : 'Perfect';
    return `<div class="game ${cls}"><div class="bar"></div>
      ${g.icon ? `<img src="${esc(g.icon)}" alt="">` : '<div></div>'}
      <div><div class="t">${esc(g.champion)} · ${res}</div><div class="q">${esc(g.queue)}${g.map ? ' · ' + esc(g.map) : ''} · ${ago(g.played_at)}</div></div>
      <div class="k">${g.k} / ${g.d} / ${g.a}<small>${ratio} KDA</small></div>
      <div class="dl">${g.delta === null || g.delta === undefined ? '<span class="muted">—</span>' : signed(g.delta, unit)}</div></div>`;
  }).join('') + '</div>';
  return `<div class="card" style="margin-bottom:20px"><div class="head"><h3>Recent games</h3>${tabs('recentTab')}</div>${body}</div>`;
}

function leaderboardCard() {
  const game = state.lbTab, unit = game === 'lol' ? 'LP' : 'RR';
  const rows = state.data.leaderboard[game];
  let body;
  if (!rows.length) body = '<p class="muted">Nobody in this server has linked a ' + (game === 'lol' ? 'League' : 'Valorant') + ' account yet.</p>';
  else body = `<table class="lb"><thead><tr><th>#</th><th>Player</th><th>Rank</th><th class="num">Games</th><th class="num">Winrate</th><th class="num">KDA</th><th class="num">${unit} (7d)</th></tr></thead><tbody>` +
    rows.map((r, i) => `<tr class="${r.me ? 'me' : ''}">
      <td class="pos">${i < 3 && r.games ? ['🥇', '🥈', '🥉'][i] : i + 1}</td>
      <td><div class="pl">${r.rank_icon ? `<img src="${esc(r.rank_icon)}" alt="">` : ''}<div>${esc(r.name)}<span class="muted">#${esc(r.tag)}</span></div></div></td>
      <td class="muted">${esc(r.rank)}</td>
      <td class="num">${r.games}</td>
      <td class="num">${r.games ? Math.round(100 * r.wins / r.games) + '%' : '—'}</td>
      <td class="num">${esc(r.kda)}</td>
      <td class="num">${r.games ? signed(r.net, unit) : '<span class="muted">—</span>'}</td></tr>`).join('') + '</tbody></table>';
  return `<div class="card" style="margin-bottom:20px"><div class="head"><h3>🏆 Server leaderboard</h3>${tabs('lbTab')}</div>${body}</div>`;
}

function gamesCard() {
  const w = state.me.wallet, d = state.data;
  const done = (w.today_done || []).map((g) => g === 'lol' ? 'League' : 'Valorant');
  const left = ['League', 'Valorant'].filter((g) => !done.includes(g));
  const tile = (label, value) => `<div class="tile"><small>${label}</small><b>${value}</b></div>`;
  const medal = (i) => i < 3 ? ['🥇', '🥈', '🥉'][i] : i + 1;
  const streak = (r) => r.streak ? '🔥 ' + r.streak : '<span class="muted">—</span>';
  const coins = (n) => `<td class="num" style="color:var(--gold)">🪙 ${Number(n).toLocaleString()}</td>`;
  const boards = {
    server: ['Server coins', d.coins || [], 'Nobody in this server has earned coins yet. Be the first with <code>/game dailyskin</code>.',
      ['Player', 'Streak', 'Coins'], (r) => `<td>${esc(r.name)}${r.title ? ` <span class="title-tag">${esc(r.title)}</span>` : ''}</td><td class="num">${streak(r)}</td>${coins(r.coins)}`],
    global: ['Global coins', d.coins_global || [], 'No one has earned coins anywhere yet.',
      ['Player', 'Streak', 'Coins'], (r) => `<td>${esc(r.name)}${r.title ? ` <span class="title-tag">${esc(r.title)}</span>` : ''}</td><td class="num">${streak(r)}</td>${coins(r.coins)}`],
    guessers: ['Top guessers', d.guessers || [], 'Nobody in this server has solved a skin yet. Try <code>/game skinguess</code>.',
      ['Player', 'Dailies', 'Practice', 'Solved'], (r) => `<td>${esc(r.name)}${r.title ? ` <span class="title-tag">${esc(r.title)}</span>` : ''}</td><td class="num">${r.daily} / ${r.daily_played}</td><td class="num">${r.practice}</td><td class="num" style="color:var(--gold)">${r.solves}</td>`],
  };
  const [, rows, empty, cols, cells] = boards[state.gameTab];
  const tabsHtml = '<div class="tabs" style="margin:0">' + Object.entries(boards).map(([k, v]) =>
    `<button class="tab ${state.gameTab === k ? 'on' : ''}" data-gametab="${k}">${v[0]}</button>`).join('') + '</div>';
  const table = rows.length ? `<table class="lb"><thead><tr><th>#</th>${cols.map((c, i) => `<th class="${i ? 'num' : ''}">${c}</th>`).join('')}</tr></thead><tbody>` +
    rows.map((r, i) => `<tr class="${r.me ? 'me' : ''}"><td class="pos">${medal(i)}</td>${cells(r)}</tr>`).join('') + '</tbody></table>'
    : `<p class="muted" style="margin:0">${empty}</p>`;
  return `<div class="card" style="margin-bottom:20px"><div class="head"><h3>🪙 Mini games</h3><span class="muted" style="font-size:13px">${left.length ? 'Daily skin still open today: ' + left.join(' & ') : '✅ Both dailies done today'}</span></div>
    <div class="tiles" style="margin-top:0">${tile('Your coins', '🪙 ' + Number(w.coins).toLocaleString())}${tile('Daily streak', '🔥 ' + w.streak)}${tile('Dailies solved', w.daily_solves + ' / ' + w.daily_played)}${tile('Best streak', '🏆 ' + w.best_streak)}</div>
    <p class="muted" style="font-size:13px;margin:12px 0 0">🎒 💡 ${w.hints} hint${w.hints === 1 ? '' : 's'} · 🧊 ${w.freezes} streak freeze${w.freezes === 1 ? '' : 's'} · spend coins with <code>/shop</code> in Discord.</p>
    <p class="muted" style="font-size:13px;margin:14px 0 24px">Play <code>/game dailyskin</code> in Discord for +1 🪙 per solve (one League and one Valorant skin a day), or <code>/game skinguess</code> just for fun.</p>
    <div class="head"><h3>🏆 Leaderboards</h3>${tabsHtml}</div>${table}</div>`;
}

function tabs(key) {
  return `<div class="tabs" style="margin:0">` + ['lol', 'val'].map((g) =>
    `<button class="tab ${state[key] === g ? 'on' : ''}" data-tabkey="${key}" data-game="${g}">${g === 'lol' ? 'League' : 'Valorant'}</button>`).join('') + '</div>';
}

function memberLabel(m) {
  const riot = m.riot.map((r) => r.id).join(', ');
  return m.name ? `${m.name} — ${riot}` : riot;
}

function modesSummary(d) {
  const names = (game) => d.mode_options[game].filter((o) => d.modes[game].includes(o.key)).map((o) => o.name.split(' (')[0]);
  return ['lol', 'val'].map((g) => `<b style="color:var(--text)">${g === 'lol' ? 'League' : 'Valorant'}:</b> ${esc(names(g).join(', ') || 'off')}`).join(' &nbsp;·&nbsp; ');
}

function modesEditor(d) {
  return ['lol', 'val'].map((game) => `<div class="modes"><div class="l">${game === 'lol' ? 'League of Legends' : 'Valorant'}</div><div class="chips">` +
    d.mode_options[game].map((o) => `<label class="mchip"><input type="checkbox" data-mode-game="${game}" value="${esc(o.key)}" ${d.modes[game].includes(o.key) ? 'checked' : ''}><span>${esc(o.name)}</span></label>`).join('') +
    '</div></div>').join('');
}

function settingsCard() {
  const d = state.data;
  const feat = d.members.find((m) => m.id === d.featured);
  const who = feat ? `<b style="color:var(--text)">${esc(memberLabel(feat))}</b>’s games only` : 'everyone’s games';
  if (!d.guild.manage) {
    return `<div class="card"><div class="head"><h3>📣 Match posts</h3></div>
      <p class="muted" style="margin:0">${d.channel ? 'Posting ' + who + ' in <b style="color:var(--text)">#' + esc(d.channel.name) + '</b>.' : 'No channel set yet. Ask a server admin to choose one.'}</p>
      <p class="muted" style="margin:10px 0 0">Modes: ${modesSummary(d)}</p>
      <p class="muted" style="font-size:13px;margin:10px 0 0">Everyone linked still shows on the leaderboard and can use <code>/lastgame</code>.</p></div>`;
  }
  const chanOpts = '<option value="">Choose a channel…</option>' + (d.channels || []).map((c) =>
    `<option value="${esc(c.id)}" ${d.channel && d.channel.id === c.id ? 'selected' : ''}>#${esc(c.name)}${c.category ? '  ·  ' + esc(c.category) : ''}</option>`).join('');
  const whoOpts = `<option value="">Everyone who’s linked</option>` + d.members.map((m) =>
    `<option value="${esc(m.id)}" ${d.featured === m.id ? 'selected' : ''}>⭐ ${esc(memberLabel(m))}</option>`).join('');
  return `<div class="card"><div class="head"><h3>📣 Match posts <span class="badge">Admin</span></h3></div>
    <div class="settings"><div><label class="l">Channel</label><select class="in" id="chan" style="margin-top:8px">${chanOpts}</select></div>
    <button class="btn btn-gold" id="savechan">Save</button></div>
    <p class="muted" style="font-size:13px;margin:12px 0 24px">Only channels where LumenBot can post are listed.</p>
    <div class="settings"><div><label class="l">Whose games get posted</label><select class="in" id="who" style="margin-top:8px">${whoOpts}</select></div>
    <button class="btn btn-gold" id="savewho">Save</button></div>
    <p class="muted" style="font-size:13px;margin:12px 0 24px">Pick one player to post only their games when they finish. Everyone linked still counts on the leaderboard and can use <code>/lastgame</code>.</p>
    <label class="l">Which game modes get posted</label>
    ${modesEditor(d)}
    <div style="display:flex;align-items:center;flex-wrap:wrap;gap:10px 14px;margin-top:16px"><button class="btn btn-gold" id="savemodes">Save modes</button>
    <span class="muted" style="font-size:13px">Untick everything for a game to stop posting it. Remakes and custom games are never posted.</span></div></div>`;
}

function render() {
  const d = state.data, g = d.guild;
  $('#main').innerHTML = `
    <div class="page-head"><div class="gi">${gicon(g)}</div><div>
      <h1>${esc(g.name)}${g.manage ? '<span class="badge">Admin</span>' : ''}</h1>
      <p>${g.members ? g.members + ' members · ' : ''}${d.channel ? 'Posting in #' + esc(d.channel.name) : 'No post channel set'}${d.featured ? ' · ⭐ Featured: ' + esc(memberLabel(d.members.find((m) => m.id === d.featured) || {riot: []})) : ''}</p></div></div>
    <div class="tw-cols"><div class="tw-col">
    <div class="cards2">${accountCard('lol', d.accounts.lol)}${accountCard('val', d.accounts.val)}</div>
    ${recentCard()}
    </div><div class="tw-col">
    ${leaderboardCard()}
    ${gamesCard()}
    ${settingsCard()}
    </div></div>`;
  bind();
}

function bind() {
  document.querySelectorAll('form[data-link]').forEach((f) => f.addEventListener('submit', async (e) => {
    e.preventDefault();
    const btn = f.querySelector('button');
    btn.disabled = true; btn.textContent = 'Linking…';
    try {
      const r = await api(`/api/guild/${state.guild}/link`, { game: f.dataset.link, riot_id: f.riot_id.value.trim(), region: f.region.value });
      if (r.verify) {
        const wrap = document.createElement('div');
        wrap.innerHTML = verifyPanel(f.dataset.link, r.verify);
        const panel = wrap.firstElementChild;
        f.replaceWith(panel);
        bindVerify(panel);
        return;
      }
      toast(r.reused ? `Linked (already verified in another server). Imported ${r.imported} recent games.` : `Linked! Imported ${r.imported} recent games.`);
      await openGuild(state.guild);
    } catch (err) { toast(err.message, false); btn.disabled = false; btn.textContent = f.closest('.addalt') ? 'Add account' : 'Link account'; }
  }));
  document.querySelectorAll('[data-known]').forEach((b) => b.addEventListener('click', async () => {
    b.disabled = true; b.textContent = 'Linking…';
    try {
      const r = await api(`/api/guild/${state.guild}/link`, { game: b.dataset.known, puuid: b.dataset.puuid });
      toast(`Linked! Imported ${r.imported} recent games.`); await openGuild(state.guild);
    } catch (err) { toast(err.message, false); b.disabled = false; b.textContent = 'Link here'; }
  }));
  document.querySelectorAll('[data-unlink]').forEach((b) => b.addEventListener('click', async () => {
    const game = b.dataset.unlink, puuid = b.dataset.puuid || null;
    if (!confirm('Unlink this account? Its stored game history in LumenBot will be deleted.')) return;
    b.disabled = true;
    try { await api(`/api/guild/${state.guild}/unlink`, { game, puuid }); toast('Account unlinked.'); await openGuild(state.guild); }
    catch (err) { toast(err.message, false); b.disabled = false; }
  }));
  document.querySelectorAll('[data-main]').forEach((b) => b.addEventListener('click', async () => {
    b.disabled = true;
    try { await api(`/api/guild/${state.guild}/main`, { game: b.dataset.main, puuid: b.dataset.puuid }); toast('Main account changed.'); await openGuild(state.guild); }
    catch (err) { toast(err.message, false); b.disabled = false; }
  }));
  document.querySelectorAll('[data-gametab]').forEach((b) => b.addEventListener('click', () => {
    state.gameTab = b.dataset.gametab; render();
  }));
  document.querySelectorAll('[data-tabkey]').forEach((b) => b.addEventListener('click', () => {
    state[b.dataset.tabkey] = b.dataset.game; render();
  }));
  const savemodes = $('#savemodes');
  if (savemodes) savemodes.addEventListener('click', async () => {
    savemodes.disabled = true;
    try {
      for (const game of ['lol', 'val']) {
        const keys = [...document.querySelectorAll(`input[data-mode-game="${game}"]:checked`)].map((i) => i.value);
        await api(`/api/guild/${state.guild}/modes`, { game, modes: keys });
      }
      toast('Saved. Only the ticked modes will be posted.');
      await openGuild(state.guild);
    } catch (err) { toast(err.message, false); savemodes.disabled = false; }
  });
  const savewho = $('#savewho');
  if (savewho) savewho.addEventListener('click', async () => {
    savewho.disabled = true;
    try {
      const r = await api(`/api/guild/${state.guild}/featured`, { user_id: $('#who').value || null });
      toast(r.featured ? 'Only the featured player’s games will be posted now.' : 'Everyone’s games will be posted again.');
      await openGuild(state.guild);
    } catch (err) { toast(err.message, false); savewho.disabled = false; }
  });
  const save = $('#savechan');
  if (save) save.addEventListener('click', async () => {
    const id = $('#chan').value;
    if (!id) return toast('Pick a channel first.', false);
    save.disabled = true;
    try { const r = await api(`/api/guild/${state.guild}/channel`, { channel_id: id }); toast(`Match posts will go to #${r.channel.name}.`); await openGuild(state.guild); }
    catch (err) { toast(err.message, false); save.disabled = false; }
  });
}

boot();

// soft light that follows the pointer across cards (LumenHub look)
if (!matchMedia('(prefers-reduced-motion: reduce)').matches) {
  document.addEventListener('pointermove', e => {
    const c = e.target.closest && e.target.closest('.hub .card');
    if (!c) return;
    const r = c.getBoundingClientRect();
    c.style.setProperty('--x', (e.clientX - r.left) + 'px');
    c.style.setProperty('--y', (e.clientY - r.top) + 'px');
  }, { passive: true });
}

// Collapsible sections: every card with a heading, and the big blocks inside them, fold away when their
// heading is clicked. What's folded is remembered in this browser.
window.lbCollapse = (() => {
  const KEY = 'lb-collapsed';
  let shut;
  try { shut = new Set(JSON.parse(localStorage.getItem(KEY) || '[]')); } catch { shut = new Set(); }
  const save = () => { try { localStorage.setItem(KEY, JSON.stringify([...shut].slice(-200))); } catch { /* private mode */ } };
  // [container, its heading, the part of the heading that gets the arrow]
  const BLOCKS = [
    ['.rw-box', ':scope > .rw-head', ':scope > b'],
    ['.lib-box', ':scope > .rw-head', ':scope > b'],
    ['.pads-wrap', ':scope > .alts-h', null],
    ['.obs-setup', ':scope > label.l', null],
    ['.sr-sp', ':scope > .sr-sp-h', ':scope > b'],
  ];
  const label = (t) => {
    const c = t.cloneNode(true);
    c.querySelectorAll('.badge, .obs-state, button, .coll-btn').forEach((x) => x.remove());
    return c.textContent.replace(/[\d/·•]+/g, ' ').replace(/\s+/g, ' ').trim().toLowerCase();
  };
  const set = (box, closed, remember) => {
    box.classList.toggle('is-closed', closed);
    const b = box.querySelector(':scope > .coll-h .coll-btn, :scope > .head .coll-btn');
    if (b) { b.setAttribute('aria-expanded', String(!closed)); b.title = closed ? 'Show' : 'Hide'; }
    if (remember) { closed ? shut.add(box.dataset.coll) : shut.delete(box.dataset.coll); save(); }
  };
  const wire = (box, head, target, kind) => {
    if (box.dataset.coll || !head || !target) return;
    const area = box.closest('.tw-cols, .tw-top') ? 'tw' : 'g';
    box.dataset.coll = `${area}:${kind}:${box.id || label(target)}`;
    head.classList.add('coll-h');
    target.classList.add('coll-t');
    const btn = document.createElement('button');
    btn.type = 'button'; btn.className = 'coll-btn'; btn.textContent = '▾';
    target.prepend(btn);
    target.addEventListener('click', (e) => {
      if (e.target.closest('a, input, select, textarea, label.sect-sw, button:not(.coll-btn)')) return;
      e.preventDefault();
      set(box, !box.classList.contains('is-closed'), true);
    });
    set(box, shut.has(box.dataset.coll), false);
  };
  const apply = (root = document) => {
    root.querySelectorAll('.main .card').forEach((c) => {
      const head = c.querySelector(':scope > .head');
      wire(c, head, head && head.querySelector(':scope > h3'), 'card');
    });
    for (const [sel, h, t] of BLOCKS) {
      root.querySelectorAll(sel).forEach((box) => {
        const head = box.querySelector(h);
        wire(box, head, head && (t ? head.querySelector(t) : head), 'blk');
      });
    }
  };
  // Open a section (and anything folded around it), e.g. when a jump button points at it.
  const open = (el) => {
    for (let n = el; n; n = n.parentElement?.closest('[data-coll]')) {
      if (n.classList?.contains('is-closed')) set(n, false, true);
    }
  };
  let queued = false;
  new MutationObserver(() => {
    if (queued) return;
    queued = true;
    requestAnimationFrame(() => { queued = false; apply(); });
  }).observe(document.documentElement, { childList: true, subtree: true });
  return { apply, open };
})();
