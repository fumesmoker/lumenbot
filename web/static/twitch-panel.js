// LumenBot dashboard: Twitch chat panel (custom commands, timed messages, built-in toggles).
// Loaded after dashboard.js and reuses its helpers ($, esc, api, toast, ago, state).
const TW_VARS = [
  ['{user}', 'who typed the command'], ['{touser}', 'the name after the command, or the user'],
  ['{channel}', 'your channel'], ['{rank}', 'your Solo/Duo rank'], ['{riotid}', 'your Riot ID'],
  ['{opgg}', 'your op.gg link'], ['{count}', 'how many times the command was used'],
  ['{pick:option 1|option 2|option 3}', 'one of the options at random (separate them with |)'],
  ['{rand:1-100}', 'a random number between the two (use 0.5-15.5 for decimals)'],
];
const EVERY = [5, 10, 15, 20, 30, 45, 60, 90, 120, 180, 240];
const tw = { data: null, editCmd: null, editTimer: null, channel: null };   // channel: null = your own, else one you mod
const twQ = () => tw.channel ? '?channel=' + encodeURIComponent(tw.channel) : '';

const twIcon = '<svg width="26" height="26" viewBox="0 0 24 24" fill="currentColor"><path d="M4.3 2 3 5.5V20h5v2.5h2.8L13.3 20h4L22 15.3V2H4.3Zm15.9 12.4-2.9 2.9h-4.7l-2.5 2.5v-2.5H6.2V3.8h14v10.6ZM17.3 7.3h-1.8v5.1h1.8V7.3Zm-4.9 0h-1.8v5.1h1.8V7.3Z"/></svg>';
const everyLabel = (m) => m < 60 ? `${m} min` : m % 60 ? `${Math.floor(m / 60)} h ${m % 60} min` : `${m / 60} h`;

async function twitchSidebar() {
  let info;
  try { info = await fetch('/api/twitch').then((r) => r.json()); } catch { return; }
  const box = document.getElementById('twside');
  if (!box) return;
  state.twitchLinked = !!info.link;
  const modded = info.modded || [], mc = info.mod_check;
  box.innerHTML = `<h4>Twitch</h4>` + (info.link
    ? `<div class="srv tw-srv" data-tw=""><div class="gi tw-gi">${twIcon}</div><div>Twitch chat<small>#${esc(info.link.login)}</small></div></div>`
    : `<a class="srv" href="/twitch"><div class="gi tw-gi">${twIcon}</div><div>Connect Twitch<small>SET UP</small></div></a>`) +
    modded.map((m) => `<div class="srv tw-srv" data-tw="${esc(m.login)}"><div class="gi tw-gi">${twIcon}</div><div>#${esc(m.login)}<small>🛡️ You’re a mod</small></div></div>`).join('') +
    `<a class="tw-modlink" href="/twitch/mod">${mc && mc.expired && !modded.length ? '🛡️ Mod access expired. Verify again'
      : mc ? '🛡️ Refresh channels you mod' : '🛡️ Mod a channel? Verify with Twitch'}</a>`;
  box.querySelectorAll('[data-tw]').forEach((el) => el.addEventListener('click', () => openTwitch(el.dataset.tw || null)));
  markTw();
  const q = new URLSearchParams(location.search);
  if (q.has('modverified')) toast(+q.get('modverified') ? `Verified! You can manage ${q.get('modverified')} channel${q.get('modverified') === '1' ? '' : 's'} you mod.` : 'Verified, but none of the channels you mod use LumenBot (or the streamer switched mod access off).', !!+q.get('modverified'));
  if (RW_MSG[q.get('reward')]) toast(...RW_MSG[q.get('reward')]);
  if (SP_MSG[q.get('spotify')]) toast(...SP_MSG[q.get('spotify')]);
  if (q.has('twitch')) {
    const want = (q.get('twitch') || '').toLowerCase();
    if (want && modded.some((m) => m.login === want)) openTwitch(want);
    else if (info.link) openTwitch(null);
    else if (!want) location.href = '/twitch';
  }
}

function markTw() {
  document.querySelectorAll('#twside [data-tw]').forEach((el) =>
    el.classList.toggle('on', state.view === 'twitch' && (el.dataset.tw || null) === tw.channel));
}

async function openTwitch(channel = null) {
  state.view = 'twitch'; state.guild = null;
  if (typeof channel !== 'string') channel = null;
  if (tw.channel !== channel) { tw.editCmd = null; tw.editTimer = null; }
  tw.channel = channel;
  if (state.me) renderServers();                 // the server list may not have loaded yet; boot() draws it then
  markTw();
  history.replaceState(null, '', '/dashboard?twitch' + (channel ? '=' + encodeURIComponent(channel) : ''));
  try { [tw.data, tw.songs] = await Promise.all([api('/api/twitch/custom' + twQ()), api('/api/twitch/songs' + twQ()).catch(() => null)]); renderTwitch(); songPoll(); obsPoll(); }
  catch (e) { $('#main').innerHTML = `<div class="empty"><h2>Couldn’t load your Twitch settings</h2><p>${esc(e.message)}</p></div>`; }
}

function varChips(target) {
  return `<div class="varchips">${TW_VARS.map(([v, d]) => `<button type="button" class="varchip" data-insert="${v}" data-target="${target}" title="${esc(d)}">${v}</button>`).join('')}</div>`;
}

function cmdForm() {
  const c = tw.editCmd || { name: '', response: '', cooldown: 10, enabled: true };
  return `<form class="twform" id="cmdform">
    <div class="twform-row">
      <div class="twf-name"><label class="l">Command</label><div class="bang"><span>!</span><input class="in" name="name" maxlength="24" placeholder="discord" value="${esc(c.name)}" required></div></div>
      <div class="twf-cd"><label class="l">Cooldown</label><select class="in" name="cooldown">${[3, 5, 10, 30, 60, 120, 300, 600].map((s) => `<option value="${s}" ${s === c.cooldown ? 'selected' : ''}>${s < 60 ? s + ' s' : s / 60 + ' min'}</option>`).join('')}</select></div>
    </div>
    <label class="l">Reply</label>
    <textarea class="in" name="response" id="cmdresp" maxlength="${tw.data.limits.message}" rows="3" placeholder="Join the Discord: discord.gg/yourserver" required>${esc(c.response)}</textarea>
    <div class="twform-foot">${varChips('cmdresp')}<span class="count" data-count="cmdresp"></span></div>
    <div class="twform-actions"><button class="btn btn-gold btn-sm" type="submit">${tw.editCmd ? 'Save changes' : 'Add command'}</button>
      ${tw.editCmd ? '<button class="btn btn-ghost btn-sm" type="button" id="cmdcancel">Cancel</button>' : ''}</div>
  </form>`;
}

const SECTION_OFF = {
  commands: 'Custom commands are off: LumenBot ignores them, and !addcom, !editcom and !delcom, in chat.',
  timers: 'Timed messages are off: nothing is posted on a schedule.',
  sounds: 'Jumpscare sounds are off: !playsound is ignored, and channel-points redeems are refunded.',
  songs: 'Song requests are off: !sr and the other song commands are ignored, and the player stops.',
  builtins: 'Built-in commands are off: LumenBot ignores !rank, !lastgame and the rest (sounds, custom commands and timers follow their own switches).',
};
const secOn = (key) => !tw.data.sections || tw.data.sections[key] !== false;
function sectSwitch(key) {
  return `<label class="switch sect-sw" title="Switch this whole section on or off"><input type="checkbox" data-section="${key}" ${secOn(key) ? 'checked' : ''}><i></i></label>`;
}
const sectNote = (key) => secOn(key) ? '' : `<p class="sect-note">⏸ ${SECTION_OFF[key]}</p>`;
const sectCls = (key) => secOn(key) ? 'card' : 'card sect-off';

const SOUND_CD = [10, 30, 60, 120, 300, 600, 1800, 3600];
const cdLabel = (s) => s < 60 ? `${s} s` : s < 3600 ? `${s / 60} min` : '1 h';

const RW_CD = [0, 10, 30, 60, 120, 300, 600, 1800, 3600];
const RW_MSG = { created: ['Redeem created! It’s on your channel now.', true], srcreated: ['Song request redeem created! It’s on your channel now.', true], allowed: ['Channel points allowed.', true],
  wrongaccount: ['That was a different Twitch account. Sign in as the channel you connected to LumenBot.', false] };

function rewardBox() {
  const s = tw.data.sound, r = s.reward, mod = tw.data.role === 'mod';
  const head = (pill) => `<div class="rw-head"><b>🎟️ Channel points redeem</b>${pill || ''}</div>`;
  if (mod) {
    return r && r.made ? `<div class="rw-box">${head(`<span class="obs-state ${r.enabled ? 'on' : ''}">${r.enabled ? '● On' : '○ Paused'}</span>`)}
      <p class="muted rw-p">Viewers can redeem <b>${esc(r.title)}</b> for ${r.cost.toLocaleString()} points. Only the streamer can change it.</p></div>` : '';
  }
  if (!r || !r.allowed) {
    return `<div class="rw-box" id="tw-redeem">${head()}
      <p class="muted rw-p">${r ? 'LumenBot lost permission to run your redeem (it was removed on Twitch). Allow it again to keep it working.'
        : 'Let viewers spend channel points on a jumpscare. LumenBot makes a <b>PlaySound (number)</b> reward on your channel, plays the sound in OBS, and refunds the points if it can’t play (for example, when OBS is closed). Needs Twitch Affiliate or Partner.'}</p>
      <a class="btn btn-gold btn-sm" href="/twitch/rewards">${r ? 'Allow again on Twitch' : 'Create the redeem'}</a></div>`;
  }
  const v = r.made ? r : { title: 'PlaySound (number)', cost: 500, cooldown: 30, per_stream: 0, per_user: 0, ask_number: true, enabled: true };
  const pill = r.made ? (r.enabled ? (r.listening ? '<span class="obs-state on">● Live on your channel</span>' : '<span class="obs-state">○ Connecting to Twitch…</span>')
    : '<span class="obs-state">○ Paused</span>') : '<span class="obs-state">○ Not created</span>';
  const cd = (c) => c === 0 ? 'No cooldown' : c < 60 ? `${c} s` : c < 3600 ? `${c / 60} min` : '1 h';
  return `<div class="rw-box" id="tw-redeem">${head(pill)}
    ${r.error && !r.made ? `<p class="rw-err">${esc(r.error)}</p>` : ''}
    <form class="twform" id="rewardform">
      <div class="twform-row">
        <div class="twf-name"><label class="l">Name on Twitch</label><input class="in" name="title" maxlength="45" required value="${esc(v.title)}"></div>
        <div class="twf-cd"><label class="l">Cost (points)</label><input class="in" name="cost" type="number" min="1" max="1000000" step="1" required value="${v.cost}"></div>
        <div class="twf-cd"><label class="l">Cooldown</label><select class="in" name="cooldown">${RW_CD.map((c) => `<option value="${c}" ${c === v.cooldown ? 'selected' : ''}>${cd(c)}</option>`).join('')}</select></div>
      </div>
      <div class="twform-row">
        <div class="twf-cd"><label class="l">Max per stream</label><input class="in" name="per_stream" type="number" min="0" max="1000" step="1" value="${v.per_stream}" title="0 = no limit"></div>
        <div class="twf-cd"><label class="l">Max per viewer per stream</label><input class="in" name="per_user" type="number" min="0" max="100" step="1" value="${v.per_user}" title="0 = no limit"></div>
        <div class="twf-name"><label class="rw-check"><input type="checkbox" name="ask_number" ${v.ask_number ? 'checked' : ''}> Viewers type a sound number <span class="muted">(otherwise it’s always random)</span></label></div>
        ${r.made ? `<div><label class="l">On</label><label class="switch" style="margin-top:10px"><input type="checkbox" name="enabled" ${v.enabled ? 'checked' : ''}><i></i></label></div>` : ''}
      </div>
      <p class="muted rw-p" style="margin-top:8px">0 means no limit. Changes go straight to Twitch. Points are refunded automatically when a sound can’t play.</p>
      <div class="twform-actions"><button class="btn btn-gold btn-sm" type="submit">${r.made ? 'Save redeem' : 'Create redeem'}</button>
        ${r.made ? '<button class="linkbtn" type="button" id="rewarddel">Delete redeem</button>' : ''}
        <button class="linkbtn" type="button" id="rewardoff">Remove LumenBot’s channel-points access</button></div>
    </form></div>`;
}

// ---------------- song requests ----------------
const mmss = (s) => { s = Math.max(0, Math.round(s || 0)); return s >= 3600 ? `${Math.floor(s / 3600)}:${String(Math.floor(s % 3600 / 60)).padStart(2, '0')}:${String(s % 60).padStart(2, '0')}` : `${Math.floor(s / 60)}:${String(s % 60).padStart(2, '0')}`; };
const srcIcon = (x) => x === 'youtube' ? '▶️' : x === 'spotify' ? '🟢' : '☁️';
const SP_MSG = { connected: ['Spotify connected. Spotify requests play in your Spotify app.', true],
  denied: ['Spotify wasn’t connected.', false], failed: ['Couldn’t connect Spotify. Try again.', false],
  notallowed: ['That Spotify account isn’t allowed yet. The LumenBot owner has to add it in Spotify’s developer dashboard first.', false],
  off: ['Spotify isn’t set up on this LumenBot yet.', false] };

function spotifyBox(d, ck) {
  const sp = d.spotify || {}, st = d.settings, owner = !!d.url;
  if (!sp.configured) return `<div class="sr-sp"><b>🟢 Spotify</b><p class="muted rw-p">Spotify isn’t set up on this LumenBot yet.</p></div>`;
  const status = sp.connected
    ? `<span class="obs-state on">● Connected${sp.name ? ' as ' + esc(sp.name) : ''}</span>${owner && sp.premium === false ? '<p class="rw-warn">Spotify Premium is needed to play requests. This account isn’t Premium.</p>' : ''}`
    : `<span class="obs-state">${sp.lost ? '○ Signed out. Connect again' : '○ Not connected'}</span>`;
  const btn = !owner ? '' : sp.connected
    ? '<button class="btn btn-ghost btn-sm" type="button" id="spout">Disconnect</button>'
    : '<a class="btn btn-gold btn-sm" href="/spotify/connect">Connect Spotify</a>';
  return `<div class="sr-sp"><div class="sr-sp-h"><b>🟢 Spotify</b> ${status} ${btn}</div>
    <p class="muted rw-p">Sign in with your Spotify (Premium) and viewers can request Spotify songs, by link or by name: <code>!sr artist - song</code>.
      They play in <b>your Spotify app</b>, in queue order with the other requests, so keep Spotify open and capture it in OBS as usual. The song player source shows the card.</p>
    <div class="sr-checks">${ck('spotify', st.spotify, 'Spotify requests')}${ck('explicit', st.explicit, 'Allow explicit songs')}</div></div>`;
}

function songPoll() {
  clearInterval(tw.songTimer);
  tw.songTimer = setInterval(async () => {
    if (state.view !== 'twitch' || document.hidden || !document.getElementById('songlive')) return;
    try { tw.songs = await api('/api/twitch/songs' + twQ()); const el = document.getElementById('songlive'); if (el) el.innerHTML = songLive(); const p = document.getElementById('songpill'); if (p) p.outerHTML = songPill(); }
    catch (_) {}
  }, 4000);
}
const songPill = () => tw.songs && tw.songs.connected ? '<span class="obs-state on" id="songpill">● Player connected</span>' : '<span class="obs-state" id="songpill">○ Player not open</span>';

function songLive() {
  const d = tw.songs, st = d.settings, n = d.now;
  const now = n ? `<div class="sr-now">
      <div class="sr-now-t"><a href="${esc(n.url)}" target="_blank" rel="noopener">${srcIcon(n.source)} ${esc(n.title)}</a>
        <span class="muted">${n.author ? esc(n.author) + ' · ' : ''}requested by ${esc(n.by)}</span></div>
      <div class="sr-prog"><i style="width:${n.length ? Math.min(100, 100 * n.at / n.length) : 0}%"></i></div>
      <div class="sr-time muted">${mmss(n.at)} / ${n.length ? mmss(n.length) : '…'}${st.paused ? ' · ⏸ paused' : ''}</div>
    </div>` : `<p class="empty-hint">${d.connected ? 'Nothing playing. Requests start straight away.' : 'Nothing playing. Songs play while the player is open in OBS.'}</p>`;
  const ctrl = `<div class="sr-ctrl">
      <button class="btn btn-ghost btn-sm" type="button" data-songact="pause">${st.paused ? '▶ Resume' : '⏸ Pause'}</button>
      <button class="btn btn-ghost btn-sm" type="button" data-songact="skip" ${n ? '' : 'disabled'}>⏭ Skip</button>
      <label class="sr-vol">🔊 <input type="range" min="0" max="100" step="5" value="${st.volume}" data-songvol> <b>${st.volume}</b></label>
    </div>`;
  const q = d.queue.length ? d.queue.map((r, i) => `<div class="twrow ${r.status === 'approval' ? 'sr-wait' : ''}">
      <div class="twrow-main"><span class="sr-n">${i + 1}</span><a href="${esc(r.url)}" target="_blank" rel="noopener">${srcIcon(r.source)} ${esc(r.title)}</a>
        <span class="twmeta">${r.author ? esc(r.author) + ' · ' : ''}${esc(r.by)}${r.status === 'approval' ? ' · waiting for approval' : ''}</span></div>
      <div class="twrow-act">${r.status === 'approval' ? `<button class="iconbtn" data-songapprove="${r.id}" title="Approve">✓</button>` : ''}
        <button class="iconbtn" data-songmove="${r.id}" data-where="top" title="Play next">⤒</button>
        <button class="iconbtn" data-songmove="${r.id}" data-where="up" title="Up">↑</button><button class="iconbtn" data-songmove="${r.id}" data-where="down" title="Down">↓</button>
        <button class="iconbtn del" data-songremove="${r.id}" title="Remove">✕</button></div></div>`).join('')
    : '<p class="empty-hint">The queue is empty.</p>';
  const hist = d.history.length ? `<details class="sr-hist"><summary>Recently played</summary>${d.history.map((r) =>
      `<div class="sr-h"><a href="${esc(r.url)}" target="_blank" rel="noopener">${esc(r.title)}</a> <span class="muted">· ${esc(r.by)}${r.status !== 'played' ? ' · ' + r.status : ''}</span></div>`).join('')}</details>` : '';
  return `${now}${ctrl}<div class="alts-h" style="margin-top:14px">Queue · ${d.queue.length}/${st.queue_max} ${d.queue.length ? '<button class="linkbtn lib-all" type="button" data-songact="clear">Clear queue</button>' : ''}</div>
    <div class="twlist">${q}</div>${hist}`;
}

function songsCard() {
  const d = tw.songs;
  if (!d) return '';
  const st = d.settings, L = d.limits;
  const opts = (list, cur, lab) => list.map((v) => `<option value="${v}" ${v === cur ? 'selected' : ''}>${lab(v)}</option>`).join('');
  const setup = d.url ? `<div class="obs-setup">
      <label class="l">Your song player link <span class="muted">· keep it private</span></label>
      <div class="obs-link"><input class="in" id="songurl" type="password" readonly value="${esc(location.origin + d.url)}" aria-label="Song player link">
        <button class="btn btn-ghost btn-sm" type="button" id="songshow">Show</button>
        <button class="btn btn-gold btn-sm" type="button" id="songcopy">Copy link</button></div>
      <ol class="obs-steps">
        <li>In OBS add another <b>Browser</b> source with this link. Width 420, height 330.</li>
        <li>Tick <b>Control audio via OBS</b>. Set it to <b>Monitor and Output</b> to hear it yourself.</li>
        <li>It shows the video with a now-playing card. Change the size and card below. The link shares its secret with your sounds overlay, so “Make a new link” above replaces both.</li>
      </ol></div>` : '';
  const ck = (name, on, label) => `<label class="rw-check"><input type="checkbox" name="${name}" ${on ? 'checked' : ''}> ${label}</label>`;
  return `<div class="${sectCls('songs')}" id="tw-songs"><div class="head"><h3>🎶 Song requests <span class="badge">${d.queue.length} queued</span></h3><div class="head-r">${songPill()}${sectSwitch('songs')}</div></div>${sectNote('songs')}
    <p class="muted" style="margin:-8px 0 16px;font-size:14px">Viewers type <code>!sr</code> with a YouTube, SoundCloud or Spotify link (or a song name once Spotify is connected). Also <code>!song</code>, <code>!queue</code>, <code>!wrongsong</code> and <code>!voteskip</code>, and mods can <code>!skip</code>. Songs over the length limit, live streams and 30-second previews are skipped as they start.
      Playing copyrighted music on Twitch can get VODs muted or draw DMCA strikes.</p>
    ${setup}
    <div id="songlive">${songLive()}</div>
    ${songRedeemBox()}
    <form class="twform" id="songform" style="margin-top:18px">
      <div class="alts-h">Rules</div>
      <div class="twform-row">
        <div class="twf-cd"><label class="l">Who can request</label><select class="in" name="who">${Object.entries(d.who_options).map(([v, l]) => `<option value="${v}" ${v === st.who ? 'selected' : ''}>${esc(l)}</option>`).join('')}</select></div>
        <div class="twf-cd"><label class="l">Longest song</label><select class="in" name="max_seconds">${opts(L.max_seconds, st.max_seconds, (v) => v ? mmss(v) : 'No limit')}</select></div>
        <div class="twf-cd"><label class="l">Songs per viewer in queue</label><select class="in" name="per_user">${opts(L.per_user, st.per_user, (v) => v)}</select></div>
      </div>
      <div class="twform-row">
        <div class="twf-cd"><label class="l">Queue size</label><select class="in" name="queue_max">${opts(L.queue_max, st.queue_max, (v) => v + ' songs')}</select></div>
        <div class="twf-cd"><label class="l">Cooldown per viewer</label><select class="in" name="cooldown">${opts(L.cooldown, st.cooldown, (v) => v ? (v < 60 ? v + ' s' : v / 60 + ' min') : 'None')}</select></div>
        <div class="twf-cd"><label class="l">Votes for !voteskip</label><select class="in" name="voteskip">${opts(L.voteskip, st.voteskip, (v) => v ? v + ' votes' : 'Off')}</select></div>
      </div>
      ${spotifyBox(d, ck)}
      <div class="sr-checks">${ck('youtube', st.youtube, 'YouTube links')}${ck('soundcloud', st.soundcloud, 'SoundCloud links')}
        ${ck('approval', st.approval, 'Mods approve requests first')}${ck('announce', st.announce, '“Now playing” in chat')}</div>
      <div class="alts-h" style="margin-top:12px">Look on stream</div>
      <div class="twform-row">
        <div class="twf-cd"><label class="l">Video</label><select class="in" name="video"><option value="1" ${st.video ? 'selected' : ''}>Full size (356×200)</option><option value="0" ${st.video ? '' : 'selected'}>Small (200×200)</option></select></div>
        <div class="twf-range"><label class="l">Card transparency <b id="clearval">${st.card_clear}</b></label><input type="range" class="range" name="card_clear" min="0" max="100" step="5" value="${st.card_clear}"></div>
      </div>
      <p class="muted rw-p" style="margin-top:6px">YouTube’s rules require its player to stay visible, so the smallest it can be is 200×200. 100 transparency hides the now-playing card.</p>
      <label class="l">Blocked words <span class="muted">· requests with one of these in the title or artist are refused (comma-separated)</span></label>
      <textarea class="in" name="blocked" rows="2" maxlength="2000" placeholder="earrape, 10 hours">${esc(d.blocked.join(', '))}</textarea>
      <div class="twform-actions"><button class="btn btn-gold btn-sm" type="submit">Save song settings</button></div>
    </form></div>`;
}

function songRedeemBox() {
  const r = tw.songs.redeem, mod = tw.data.role === 'mod';
  const head = (pill) => `<div class="rw-head"><b>🎟️ Song request redeem</b>${pill || ''}</div>`;
  if (mod) {
    return r && r.made ? `<div class="rw-box" style="margin-top:16px">${head(`<span class="obs-state ${r.enabled ? 'on' : ''}">${r.enabled ? '● On' : '○ Paused'}</span>`)}
      <p class="muted rw-p">Viewers can redeem <b>${esc(r.title)}</b> for ${r.cost.toLocaleString()} points. Only the streamer can change it.</p></div>` : '';
  }
  if (!r) return '';
  if (!r.allowed) {
    return `<div class="rw-box" style="margin-top:16px">${head()}
      <p class="muted rw-p">${r.lost ? 'LumenBot lost permission to manage your channel points. Allow it again to keep your redeems working.'
        : 'Let viewers spend channel points on a song. LumenBot makes a <b>Song request</b> reward where they paste a YouTube, SoundCloud or Spotify link (or a song name with Spotify). It follows your song rules, skips the chat cooldown and per-viewer limit, and refunds the points if the song can’t be added. Needs Twitch Affiliate or Partner.'}</p>
      <a class="btn btn-gold btn-sm" href="/twitch/rewards?for=songs">${r.lost ? 'Allow again on Twitch' : 'Create the song redeem'}</a></div>`;
  }
  const v = r.made ? r : { title: 'Song request', cost: 1000, cooldown: 0, per_stream: 0, per_user: 0, enabled: true };
  const pill = r.made ? (r.enabled ? (r.listening ? '<span class="obs-state on">● Live on your channel</span>' : '<span class="obs-state">○ Connecting to Twitch…</span>')
    : '<span class="obs-state">○ Paused</span>') : '<span class="obs-state">○ Not created</span>';
  const cd = (c) => c === 0 ? 'No cooldown' : c < 60 ? `${c} s` : c < 3600 ? `${c / 60} min` : '1 h';
  return `<div class="rw-box" style="margin-top:16px">${head(pill)}
    ${r.error && !r.made ? `<p class="rw-err">${esc(r.error)}</p>` : ''}
    <p class="muted rw-p">Viewers paste a link (or a song name with Spotify) when they redeem. Your song rules apply; the points are refunded if it can’t be added.</p>
    <form class="twform" id="srrewardform">
      <div class="twform-row">
        <div class="twf-name"><label class="l">Name on Twitch</label><input class="in" name="title" maxlength="45" required value="${esc(v.title)}"></div>
        <div class="twf-cd"><label class="l">Cost (points)</label><input class="in" name="cost" type="number" min="1" max="1000000" step="1" required value="${v.cost}"></div>
        <div class="twf-cd"><label class="l">Cooldown</label><select class="in" name="cooldown">${RW_CD.map((c) => `<option value="${c}" ${c === v.cooldown ? 'selected' : ''}>${cd(c)}</option>`).join('')}</select></div>
      </div>
      <div class="twform-row">
        <div class="twf-cd"><label class="l">Max per stream</label><input class="in" name="per_stream" type="number" min="0" max="1000" step="1" value="${v.per_stream}" title="0 = no limit"></div>
        <div class="twf-cd"><label class="l">Max per viewer per stream</label><input class="in" name="per_user" type="number" min="0" max="100" step="1" value="${v.per_user}" title="0 = no limit"></div>
        ${r.made ? `<div><label class="l">On</label><label class="switch" style="margin-top:10px"><input type="checkbox" name="enabled" ${v.enabled ? 'checked' : ''}><i></i></label></div>` : ''}
      </div>
      <div class="twform-actions"><button class="btn btn-gold btn-sm" type="submit">${r.made ? 'Save redeem' : 'Create redeem'}</button>
        ${r.made ? '<button class="linkbtn" type="button" id="srrewarddel">Delete redeem</button>' : ''}</div>
    </form></div>`;
}

function bindSongs() {
  const live = document.getElementById('songlive');
  if (!live) return;
  const songDo = async (body, okText) => {
    try { await api('/api/twitch/custom', Object.assign({ channel: tw.channel }, body)); if (okText) toast(okText);
      tw.songs = await api('/api/twitch/songs' + twQ()); live.innerHTML = songLive(); return true; }
    catch (e) { toast(e.message, false); return false; }
  };
  live.addEventListener('click', (e) => {
    const b = e.target.closest('button'); if (!b) return;
    if (b.dataset.songact === 'pause') songDo({ action: 'song_pause', paused: !tw.songs.settings.paused });
    else if (b.dataset.songact === 'skip') songDo({ action: 'song_skip' }, 'Skipped.');
    else if (b.dataset.songact === 'clear') { if (confirm('Remove every song from the queue?')) songDo({ action: 'song_clear' }, 'Queue cleared.'); }
    else if (b.dataset.songmove) songDo({ action: 'song_move', id: +b.dataset.songmove, where: b.dataset.where });
    else if (b.dataset.songremove) songDo({ action: 'song_remove', id: +b.dataset.songremove }, 'Removed.');
    else if (b.dataset.songapprove) songDo({ action: 'song_approve', id: +b.dataset.songapprove }, 'Approved.');
  });
  live.addEventListener('input', (e) => { if (e.target.matches('[data-songvol]')) e.target.nextElementSibling.textContent = e.target.value; });
  live.addEventListener('change', (e) => { if (e.target.matches('[data-songvol]')) songDo({ action: 'song_volume', volume: +e.target.value }); });
  const f = document.getElementById('songform');
  const rng = f.elements.card_clear;
  rng.addEventListener('input', () => { document.getElementById('clearval').textContent = rng.value; });
  f.addEventListener('submit', (e) => {
    e.preventDefault(); const x = f.elements;
    twDo({ action: 'song_save', who: x.who.value, max_seconds: +x.max_seconds.value, per_user: +x.per_user.value,
      queue_max: +x.queue_max.value, cooldown: +x.cooldown.value, voteskip: +x.voteskip.value, youtube: x.youtube.checked,
      soundcloud: x.soundcloud.checked, approval: x.approval.checked, announce: x.announce.checked, video: x.video.value === '1',
      card_clear: +x.card_clear.value, blocked: x.blocked.value, spotify: !!(x.spotify && x.spotify.checked),
      explicit: x.explicit ? x.explicit.checked : true }, 'Song settings saved.');
  });
  const rf = document.getElementById('srrewardform');
  rf?.addEventListener('submit', (e) => {
    e.preventDefault(); const x = rf.elements;
    twDo({ action: 'songreward_save', title: x.title.value, cost: +x.cost.value, cooldown: +x.cooldown.value, per_stream: +x.per_stream.value,
      per_user: +x.per_user.value, enabled: x.enabled ? x.enabled.checked : true }, tw.songs.redeem.made ? 'Redeem saved.' : 'Song request redeem created!');
  });
  $('#srrewarddel')?.addEventListener('click', () => { if (confirm('Delete the song request redeem from your channel?')) twDo({ action: 'songreward_delete' }, 'Redeem deleted.'); });
  $('#spout')?.addEventListener('click', () => { if (confirm('Disconnect Spotify? Spotify requests stop until you connect again.')) twDo({ action: 'song_spotify_disconnect' }, 'Spotify disconnected.'); });
  $('#songshow')?.addEventListener('click', (e) => {
    const i = $('#songurl'); const hide = i.type === 'text'; i.type = hide ? 'password' : 'text'; e.currentTarget.textContent = hide ? 'Show' : 'Hide';
  });
  $('#songcopy')?.addEventListener('click', async () => {
    try { await navigator.clipboard.writeText($('#songurl').value); toast('Link copied. Add it to OBS as a Browser source.'); }
    catch (_) { const i = $('#songurl'); i.type = 'text'; i.select(); toast('Press Ctrl+C to copy.'); }
  });
}

function libraryBox() {
  const L = tw.data.sound.library;
  if (!L) return '';
  const on = L.defaults.filter((d) => d.on).length;
  const sec = (x) => x ? `${x} s` : '';
  const defs = L.defaults.map((d) => `<div class="libchip ${d.on ? 'on' : ''}">
      <label><input type="checkbox" data-deffile="${esc(d.file)}" ${d.on ? 'checked' : ''}><span class="lib-name">${esc(d.name)}</span><small>${sec(d.seconds)}</small></label>
      <button type="button" class="iconbtn" data-hearq="d=${d.d}" title="Preview here (only you hear it)" aria-label="Preview ${esc(d.name)}">🎧</button></div>`).join('');
  const own = L.own.length ? L.own.map((u) => `<div class="twrow">
      <div class="twrow-main"><b class="lib-own">${esc(u.name)}</b><span class="twmeta">${sec(u.seconds)}</span></div>
      <div class="twrow-act"><button class="iconbtn" data-hearq="u=${u.id}" title="Preview here">🎧</button>
        <button class="iconbtn" data-usrename="${u.id}" title="Rename">✎</button><button class="iconbtn del" data-usdel="${u.id}" title="Delete">🗑</button></div></div>`).join('')
    : '<p class="empty-hint">No sounds of your own yet. Upload one below.</p>';
  return `<div class="lib-box">
    <div class="rw-head"><b>🎵 Sound library</b><span class="obs-state">${on + L.own.length} in use</span></div>
    <p class="muted rw-p">Choose which default sounds ${tw.data.role === 'mod' ? 'this channel uses' : 'you want'} and add your own. The soundboard below, chat and the redeem all use this list.</p>
    <div class="alts-h">Default sounds · ${on}/${L.defaults.length} on <button class="linkbtn lib-all" type="button" data-defall="1">All on</button> <button class="linkbtn lib-all" type="button" data-defall="0">All off</button></div>
    <div class="libgrid">${defs}</div>
    <div class="alts-h" style="margin-top:16px">${tw.data.role === 'mod' ? 'Channel’s' : 'Your'} sounds · ${L.own.length}/${L.max_own}</div>
    <div class="twlist">${own}</div>
    ${L.own.length < L.max_own ? `<form class="twform lib-up" id="upform">
      <div class="twform-row">
        <div class="twf-name"><label class="l">Sound file</label><input class="in" type="file" name="file" accept="audio/*,.mp3,.wav,.ogg,.m4a,.flac" required></div>
        <div class="twf-name"><label class="l">Name <span class="muted">(optional)</span></label><input class="in" name="name" maxlength="40" placeholder="vine boom"></div>
        <div><button class="btn btn-gold btn-sm" type="submit">Upload</button></div>
      </div>
      <p class="muted rw-p" style="margin-top:8px">mp3, wav, ogg, m4a or flac · up to 3 MB · cut at 15 s · volume levelled automatically. Sounds that are already on the server aren’t uploaded twice. Only upload sounds you’re allowed to use.</p>
    </form>` : ''}
  </div>`;
}

// The OBS status stays current while the page is open. The bot verifies it whenever a stream starts.
const obsPill = (o) => o.obs ? `<span class="obs-state on" id="obspill">● ${o.live ? 'Live · OBS connected' : 'OBS connected'}</span>`
  : `<span class="obs-state${o.missing ? ' warn' : ''}" id="obspill">${o.missing ? '⚠ Live, but OBS overlay isn’t open' : o.live ? '○ Live · waiting for OBS' : '○ OBS not connected'}</span>`;
function showObs(o) {
  if (!tw.data?.sound) return;
  tw.data.sound.obs = o.obs; tw.obs = o;
  const p = document.getElementById('obspill'); if (p) p.outerHTML = obsPill(o);
}
const obsSeen = () => showObs({ live: !!tw.obs?.live, obs: true, missing: false });
async function checkObs() {
  const ch = tw.channel;
  try { const o = await api('/api/twitch/obs' + twQ()); if (tw.channel === ch) showObs(o); } catch (_) {}
}
function obsPoll() {
  clearInterval(tw.obsTimer);
  tw.obs = null;
  checkObs();
  tw.obsTimer = setInterval(() => { if (state.view === 'twitch' && !document.hidden && document.getElementById('obspill')) checkObs(); }, 10000);
}

function soundCard() {
  const s = tw.data.sound;
  if (!s) return '';
  const opts = (list, cur) => list.map(([v, l]) => `<option value="${esc(v)}" ${String(v) === String(cur) ? 'selected' : ''}>${esc(l)}</option>`).join('');
  const mod = tw.data.role === 'mod';
  const status = obsPill({ live: tw.obs?.live, missing: tw.obs?.missing && !s.obs, obs: s.obs });
  const setup = s.url ? `<div class="obs-setup">
      <label class="l">Your OBS overlay link <span class="muted">· keep it private, anyone with it can see your sounds pop up</span></label>
      <div class="obs-link"><input class="in" id="obsurl" type="password" readonly value="${esc(location.origin + s.url)}" aria-label="OBS overlay link">
        <button class="btn btn-ghost btn-sm" type="button" id="obsshow">Show</button>
        <button class="btn btn-gold btn-sm" type="button" id="obscopy">Copy link</button></div>
      <ol class="obs-steps">
        <li>In OBS, click <b>+</b> under <b>Sources</b> → <b>Browser</b>, and paste the link as the <b>URL</b>. Width 600, height 160.</li>
        <li>Tick <b>Control audio via OBS</b>, so the sound goes into your stream.</li>
        <li>To hear it yourself too: <b>Edit → Advanced Audio Properties</b> → set the source to <b>Monitor and Output</b>.</li>
      </ol>
      <p class="muted" style="font-size:12.5px;margin:6px 0 0">Add <code>?volume=60</code> to the link to make it quieter, or <code>?popup=0</code> to hide the pop-up.
        Link leaked? <button class="linkbtn" type="button" id="obsreset">Make a new link</button> (the old one stops working).</p>
    </div>` : `<p class="muted" style="font-size:13.5px;margin:0 0 14px">The streamer adds the overlay link to OBS from their own dashboard.</p>`;
  const form = `<form class="twform" id="soundform">
      <div class="twform-row">
        <div class="twf-name"><label class="l">Who can use !playsound</label><select class="in" name="who">${opts(Object.entries(s.who_options), s.who)}</select></div>
        <div class="twf-cd"><label class="l">Cooldown</label><select class="in" name="cooldown">${opts(SOUND_CD.map((c) => [c, cdLabel(c)]), s.cooldown)}</select></div>
      </div>
      <div class="twform-actions"><button class="btn btn-gold btn-sm" type="submit">Save</button>
        <button class="btn btn-ghost btn-sm" type="button" id="soundtest">🔊 Test sound</button>
        <button class="btn btn-ghost btn-sm" type="button" id="obsrecheck">↻ Check OBS</button></div>
    </form>`;
  const pads = (s.sounds || []).length ? `<div class="pads">${s.sounds.map((x) => `<div class="pad">
      <button class="pad-play" data-soundplay="${x.n}" title="Play on stream"><span class="pad-n">${x.n}</span><span class="pad-name">${esc(x.name)}</span><span class="pad-len">${x.seconds ? x.seconds + ' s' : ''}</span></button>
      <button class="iconbtn pad-hear" data-soundhear="${x.n}" title="Preview here (only you hear it)" aria-label="Preview ${esc(x.name)}">🎧</button></div>`).join('')}</div>
    <p class="muted" style="font-size:12.5px;margin:10px 0 0">Click a sound to play it on stream (${mod ? 'the streamer’s' : 'your'} OBS has to be open). 🎧 plays it only in your browser. In chat: <code>!playsound 7</code>.</p>` : '';
  return `<div class="${sectCls('sounds')}" id="tw-sounds"><div class="head"><h3>🔊 Jumpscare sounds <span class="badge">${s.count} sound${s.count === 1 ? '' : 's'}</span></h3><div class="head-r">${status}${sectSwitch('sounds')}</div></div>${sectNote('sounds')}
    <p class="muted" style="margin:-8px 0 16px;font-size:14px">When someone types <code>!playsound</code> in ${mod ? 'chat' : 'your chat'}, a random sound plays on stream through ${mod ? 'the streamer’s' : 'your'} OBS, with a little pop-up saying who did it.
      <code>!playsound 3</code> plays sound #3. Sounds only play while the overlay is open in OBS.</p>
    ${setup}${form}${libraryBox()}${rewardBox()}
    ${pads ? `<div class="pads-wrap" id="tw-board"><div class="alts-h">Soundboard</div>${pads}</div>` : ''}</div>`;
}

function timerForm() {
  const t = tw.editTimer || { message: '', every: 15, min_lines: 5, enabled: true };
  const idx = Math.max(0, EVERY.indexOf(t.every));
  return `<form class="twform" id="timerform">
    <label class="l">Message</label>
    <textarea class="in" name="message" id="timermsg" maxlength="${tw.data.limits.message}" rows="3" placeholder="Enjoying the stream? Follow so you don't miss the next one 💜" required>${esc(t.message)}</textarea>
    <div class="twform-foot">${varChips('timermsg')}<span class="count" data-count="timermsg"></span></div>
    <div class="twform-row">
      <div class="twf-range"><label class="l">Post every <b id="everyval">${everyLabel(EVERY[idx])}</b></label>
        <input type="range" min="0" max="${EVERY.length - 1}" step="1" value="${idx}" name="every" class="range"></div>
      <div class="twf-cd"><label class="l">Only if chat is active</label><select class="in" name="min_lines">${[[0, 'Always post'], [2, '2+ messages'], [5, '5+ messages'], [10, '10+ messages'], [20, '20+ messages'], [50, '50+ messages']].map(([v, l]) => `<option value="${v}" ${v === t.min_lines ? 'selected' : ''}>${l}</option>`).join('')}</select></div>
    </div>
    <div class="twform-actions"><button class="btn btn-gold btn-sm" type="submit">${tw.editTimer ? 'Save changes' : 'Add timed message'}</button>
      ${tw.editTimer ? '<button class="btn btn-ghost btn-sm" type="button" id="timercancel">Cancel</button>' : ''}</div>
  </form>`;
}

function renderTwitch() {
  const d = tw.data, L = d.limits;
  const status = !d.enabled ? '<span class="pill">Paused</span>' : d.joined ? '<span class="pill on">In chat</span>' : '<span class="pill">Joining…</span>';
  const cmds = d.commands.length ? d.commands.map((c) => `
    <div class="twrow ${c.enabled ? '' : 'off'}">
      <div class="twrow-main"><code class="twname">!${esc(c.name)}</code><p>${esc(c.response)}</p>
        <span class="twmeta">${c.cooldown < 60 ? c.cooldown + ' s' : c.cooldown / 60 + ' min'} cooldown · used ${c.uses.toLocaleString()}×</span></div>
      <div class="twrow-act"><label class="switch" title="On / off"><input type="checkbox" data-cmdtoggle="${c.id}" ${c.enabled ? 'checked' : ''}><i></i></label>
        <button class="iconbtn" data-cmdedit="${c.id}" title="Edit">✎</button><button class="iconbtn del" data-cmddel="${c.id}" title="Delete">🗑</button></div>
    </div>`).join('') : '<p class="empty-hint">No custom commands yet. Add your Discord, socials, PC specs, schedule…</p>';
  const timers = d.timers.length ? d.timers.map((t) => `
    <div class="twrow ${t.enabled ? '' : 'off'}">
      <div class="twrow-main"><span class="twclock">⏱ ${everyLabel(t.every)}</span><p>${esc(t.message)}</p>
        <span class="twmeta">${t.min_lines ? `needs ${t.min_lines}+ chat messages` : 'posts even if chat is quiet'} · last posted ${t.last_sent ? ago(t.last_sent) : 'never'}</span></div>
      <div class="twrow-act"><label class="switch" title="On / off"><input type="checkbox" data-timertoggle="${t.id}" ${t.enabled ? 'checked' : ''}><i></i></label>
        <button class="iconbtn" data-timersend="${t.id}" title="Send now">➤</button>
        <button class="iconbtn" data-timeredit="${t.id}" title="Edit">✎</button><button class="iconbtn del" data-timerdel="${t.id}" title="Delete">🗑</button></div>
    </div>`).join('') : '<p class="empty-hint">No timed messages yet. They’re great for socials, follow reminders and sponsor lines.</p>';
  $('#main').innerHTML = `
    <div class="page-head"><div class="gi tw-head">${twIcon}</div><div>
      <h1>#${esc(d.channel)} ${status}${d.role === 'mod' ? ' <span class="pill">🛡️ Mod</span>' : ''}</h1>
      <p>Bot account ${esc(d.bot_login || 'LumenBot')}${d.account ? ' · League account ' + esc(d.account) : ''}${d.role === 'mod' ? ' · You’re editing as a moderator' : ' · <a href="/twitch">Channel settings</a>'}</p></div>
      <nav class="tw-jump" aria-label="Jump to section">${[['commands', '💬', 'Commands'], ['timers', '⏱', 'Timers'], ['builtins', '⚙️', 'Built-ins'],
        ['sounds', '🔊', 'Sounds'], ['board', '🎛️', 'Soundboard'], ['redeem', '🎁', 'Redeem'], ['songs', '🎶', 'Songs']]
        .map(([k, i, l]) => `<button type="button" class="tw-jb" data-jump="tw-${k}"><span>${i}</span>${l}</button>`).join('')}</nav></div>
    <div class="tw-top">
    ${d.role === 'owner' ? `<div class="card twmods"><div><b>🛡️ Let my Twitch mods manage LumenBot</b><p class="muted">Your mods sign in on this dashboard, verify with Twitch, and can edit commands, timers, built-ins and sound settings for your channel. They can’t disconnect the bot or change your League account. They can’t see your OBS overlay link.</p></div>
      <label class="switch"><input type="checkbox" id="modsmanage" ${d.mods_manage ? 'checked' : ''}><i></i></label></div>` : ''}

    <div class="card twsafe"><span class="shield">🛡️</span><div><b>Safe by default.</b> LumenBot won’t save or send slurs or hateful language, including disguised spellings.
      Everything the bot says is checked again before it’s posted, including viewer names and Riot IDs, which get masked with ***.</div></div>
    </div>

    <div class="tw-cols" data-balance><div class="tw-col">
    <div class="${sectCls('commands')}" id="tw-commands"><div class="head"><h3>💬 Custom commands <span class="badge">${d.commands.length}/${L.commands}</span></h3>${sectSwitch('commands')}</div>${sectNote('commands')}
      <p class="muted" style="margin:-8px 0 16px;font-size:14px">You and your mods can also type <code>!addcom !name reply</code>, <code>!editcom</code> and <code>!delcom</code> in chat. Commands made there show up here too.</p>
      <div class="twlist">${cmds}</div>${cmdForm()}</div>

    <div class="${sectCls('timers')}" id="tw-timers"><div class="head"><h3>⏱ Timed messages <span class="badge">${d.timers.length}/${L.timers}</span></h3>${sectSwitch('timers')}</div>${sectNote('timers')}
      <p class="muted" style="margin:-8px 0 16px;font-size:14px">Posted on a schedule while LumenBot is in your chat. A timer waits until chat has been active, so the bot never talks to an empty room. You and your mods can also use <code>!addtimer 15 message</code>, <code>!timers</code> and <code>!deltimer 2</code> in chat.</p>
      <div class="twlist">${timers}</div>${timerForm()}</div>

    <div class="${sectCls('builtins')}" id="tw-builtins"><div class="head"><h3>⚙️ Built-in commands</h3>${sectSwitch('builtins')}</div>${sectNote('builtins')}
      <p class="muted" style="margin:-8px 0 16px;font-size:14px">Switch off any LumenBot command you don’t want in your chat. Changes apply straight away.</p>
      <div class="builtins">${d.builtins.map((b) => `<label class="bi ${b.on ? 'on' : ''}"><input type="checkbox" data-builtin="${b.key}" ${b.on ? 'checked' : ''}>
        <span class="bi-top"><code>!${esc(b.key)}</code><i class="bi-sw"></i></span><span class="bi-d">${esc(b.desc)}</span></label>`).join('')}</div></div>
    </div><div class="tw-col">
    ${soundCard()}
    ${songsCard()}
    </div></div>`;
  bindTwitch();
}

async function twDo(body, okText) {
  try { await api('/api/twitch/custom', Object.assign({ channel: tw.channel }, body)); if (okText) toast(okText);
    [tw.data, tw.songs] = await Promise.all([api('/api/twitch/custom' + twQ()), api('/api/twitch/songs' + twQ()).catch(() => tw.songs)]); renderTwitch(); return true; }
  catch (e) { toast(e.message, false); return false; }
}

function bindTwitch() {
  if (window.lbCollapse) lbCollapse.apply();
  balanceCols();
  document.querySelectorAll('[data-jump]').forEach((b) => {
    const el = document.getElementById(b.dataset.jump);
    if (!el) { b.remove(); return; }
    b.addEventListener('click', () => {
      if (window.lbCollapse) lbCollapse.open(el);
      el.scrollIntoView({ behavior: matchMedia('(prefers-reduced-motion: reduce)').matches ? 'auto' : 'smooth', block: 'start' });
      el.classList.remove('tw-flash'); void el.offsetWidth; el.classList.add('tw-flash');
    });
  });
  const counts = () => document.querySelectorAll('[data-count]').forEach((c) => {
    const el = document.getElementById(c.dataset.count); c.textContent = `${el.value.length}/${tw.data.limits.message}`;
  });
  document.querySelectorAll('#cmdresp, #timermsg').forEach((t) => t.addEventListener('input', counts)); counts();
  document.querySelectorAll('.varchip').forEach((b) => b.addEventListener('click', () => {
    const t = document.getElementById(b.dataset.target), v = b.dataset.insert;
    const at = t.selectionStart ?? t.value.length;
    t.value = t.value.slice(0, at) + v + t.value.slice(t.selectionEnd ?? at); t.focus();
    t.selectionStart = t.selectionEnd = at + v.length; counts();
  }));
  const range = document.querySelector('input[name="every"]');
  if (range) range.addEventListener('input', () => { $('#everyval').textContent = everyLabel(EVERY[range.value]); });

  $('#cmdform').addEventListener('submit', async (e) => {
    e.preventDefault(); const f = e.target;
    const ok = await twDo({ action: 'cmd_save', id: tw.editCmd?.id || null, name: f.name.value, response: f.response.value,
      cooldown: +f.cooldown.value, enabled: tw.editCmd ? tw.editCmd.enabled : true }, tw.editCmd ? 'Command saved.' : `!${f.name.value.replace(/^!/, '').toLowerCase()} added. Try it in your chat!`);
    if (ok) { tw.editCmd = null; renderTwitch(); }
  });
  $('#timerform').addEventListener('submit', async (e) => {
    e.preventDefault(); const f = e.target;
    const ok = await twDo({ action: 'timer_save', id: tw.editTimer?.id || null, message: f.message.value, every: EVERY[f.every.value],
      min_lines: +f.min_lines.value, enabled: tw.editTimer ? tw.editTimer.enabled : true }, tw.editTimer ? 'Timed message saved.' : 'Timed message added.');
    if (ok) { tw.editTimer = null; renderTwitch(); }
  });
  const sf = $('#soundform');
  if (sf) {
    sf.addEventListener('submit', (e) => {
      e.preventDefault();
      twDo({ action: 'sound_save', who: sf.who.value, cooldown: +sf.cooldown.value, enabled: secOn('sounds') }, 'Sound settings saved.');
    });
    $('#soundtest').addEventListener('click', async (e) => {
      const b = e.currentTarget; b.disabled = true;
      try { const r = await api('/api/twitch/custom', { action: 'sound_test', channel: tw.channel }); toast(`Playing ${r.played} on stream.`); obsSeen(); }
      catch (err) { toast(err.message, false); }
      setTimeout(() => { b.disabled = false; }, 2000);
    });
    $('#obsrecheck').addEventListener('click', async () => {
      try { tw.data = await api('/api/twitch/custom' + twQ()); renderTwitch(); toast(tw.data.sound.obs ? 'OBS is connected.' : 'OBS isn’t connected yet.', !!tw.data.sound.obs); }
      catch (err) { toast(err.message, false); }
    });
  }
  document.querySelectorAll('[data-deffile]').forEach((i) => i.addEventListener('change', () =>
    twDo({ action: 'sound_default', file: i.dataset.deffile, on: i.checked })));
  document.querySelectorAll('[data-defall]').forEach((b) => b.addEventListener('click', () =>
    twDo({ action: 'sound_default', all: true, on: b.dataset.defall === '1' }, b.dataset.defall === '1' ? 'All default sounds on.' : 'All default sounds off.')));
  document.querySelectorAll('[data-hearq]').forEach((b) => b.addEventListener('click', () => {
    if (tw.audio) tw.audio.pause();
    tw.audio = new Audio('/api/twitch/sound-file?' + b.dataset.hearq + (tw.channel ? '&channel=' + encodeURIComponent(tw.channel) : ''));
    tw.audio.volume = 0.5;
    tw.audio.play().catch(() => toast('Couldn’t play that here.', false));
  }));
  document.querySelectorAll('[data-usrename]').forEach((b) => b.addEventListener('click', () => {
    const u = tw.data.sound.library.own.find((x) => x.id === +b.dataset.usrename);
    const name = u && prompt('New name for this sound:', u.name);
    if (name && name.trim()) twDo({ action: 'usound_rename', id: u.id, name: name.trim() }, 'Renamed.');
  }));
  document.querySelectorAll('[data-usdel]').forEach((b) => b.addEventListener('click', () => {
    const u = tw.data.sound.library.own.find((x) => x.id === +b.dataset.usdel);
    if (u && confirm(`Delete “${u.name}”? Sound numbers after it move up by one.`)) twDo({ action: 'usound_delete', id: u.id }, 'Sound deleted.');
  }));
  const up = $('#upform');
  if (up) up.addEventListener('submit', async (e) => {
    e.preventDefault();
    const f = up.elements, file = f.file.files[0], btn = up.querySelector('[type=submit]');
    if (!file) return;
    if (file.size > 3 * 1024 * 1024) { toast('That file is too big. Sounds can be up to 3 MB.', false); return; }
    const fd = new FormData(); fd.append('name', f.name.value.trim()); fd.append('file', file);
    btn.disabled = true; btn.textContent = 'Uploading…';
    try {
      const r = await fetch('/api/twitch/sound-upload' + twQ(), { method: 'POST', headers: { 'X-LumenBot': '1' }, body: fd });
      const j = await r.json().catch(() => ({}));
      if (!r.ok) throw new Error(j.error || 'Upload failed.');
      toast(j.message || `Added “${j.name}” as sound #${j.n}.`);
      tw.data = await api('/api/twitch/custom' + twQ()); renderTwitch();
    } catch (err) { toast(err.message, false); btn.disabled = false; btn.textContent = 'Upload'; }
  });
  document.querySelectorAll('[data-section]').forEach((i) => i.addEventListener('change', () => {
    const names = { commands: 'Custom commands', timers: 'Timed messages', sounds: 'Jumpscare sounds', songs: 'Song requests', builtins: 'Built-in commands' };
    twDo({ action: 'section', key: i.dataset.section, on: i.checked }, `${names[i.dataset.section]} switched ${i.checked ? 'on' : 'off'}.`);
  }));
  bindSongs();
  const rf = $('#rewardform');
  if (rf) rf.addEventListener('submit', async (e) => {
    e.preventDefault(); const btn = rf.querySelector('[type=submit]'); btn.disabled = true;
    const made = tw.data.sound.reward && tw.data.sound.reward.made;
    const f = rf.elements;
    await twDo({ action: 'reward_save', title: f.title.value, cost: +f.cost.value, cooldown: +f.cooldown.value,
      per_stream: +f.per_stream.value || 0, per_user: +f.per_user.value || 0, ask_number: f.ask_number.checked,
      enabled: f.enabled ? f.enabled.checked : true }, made ? 'Redeem saved on Twitch.' : 'Redeem created! It’s on your channel now.');
    btn.disabled = false;
  });
  $('#rewarddel')?.addEventListener('click', () => {
    if (confirm('Delete the channel-points redeem from your Twitch channel?')) twDo({ action: 'reward_delete' }, 'Redeem deleted.');
  });
  $('#rewardoff')?.addEventListener('click', () => {
    if (confirm('Delete the redeem and remove LumenBot’s access to your channel points?')) twDo({ action: 'reward_disconnect' }, 'Channel-points access removed.');
  });
  $('#obsshow')?.addEventListener('click', (e) => {
    const i = $('#obsurl'); const hide = i.type === 'text';
    i.type = hide ? 'password' : 'text'; e.currentTarget.textContent = hide ? 'Show' : 'Hide';
  });
  $('#obscopy')?.addEventListener('click', async () => {
    try { await navigator.clipboard.writeText($('#obsurl').value); toast('Link copied. Paste it into an OBS Browser source.'); }
    catch (_) { const i = $('#obsurl'); i.type = 'text'; i.select(); toast('Press Ctrl+C to copy.'); }
  });
  $('#obsreset')?.addEventListener('click', () => {
    if (confirm('Make a new overlay link? The old link stops working, so you’ll need to paste the new one into OBS.'))
      twDo({ action: 'overlay_reset' }, 'New link made. Paste it into OBS.');
  });
  document.querySelectorAll('[data-soundplay]').forEach((b) => b.addEventListener('click', async () => {
    b.classList.add('busy');
    try { await api('/api/twitch/custom', { action: 'sound_play', n: +b.dataset.soundplay, channel: tw.channel }); toast(`Playing #${b.dataset.soundplay} on stream.`); obsSeen(); }
    catch (err) { toast(err.message, false); }
    setTimeout(() => b.classList.remove('busy'), 800);
  }));
  document.querySelectorAll('[data-soundhear]').forEach((b) => b.addEventListener('click', () => {
    if (tw.audio) tw.audio.pause();
    tw.audio = new Audio('/api/twitch/sound-file?n=' + b.dataset.soundhear + (tw.channel ? '&channel=' + encodeURIComponent(tw.channel) : ''));
    tw.audio.volume = 0.5;
    tw.audio.play().catch(() => toast('Couldn’t play that here.', false));
  }));
  $('#modsmanage')?.addEventListener('change', (e) => twDo({ action: 'mods_manage', enabled: e.target.checked },
    e.target.checked ? 'Your mods can manage LumenBot now.' : 'Mod access switched off.'));
  $('#cmdcancel')?.addEventListener('click', () => { tw.editCmd = null; renderTwitch(); });
  $('#timercancel')?.addEventListener('click', () => { tw.editTimer = null; renderTwitch(); });
  const byId = (list, id) => list.find((x) => x.id === +id);
  document.querySelectorAll('[data-cmdedit]').forEach((b) => b.addEventListener('click', () => {
    tw.editCmd = byId(tw.data.commands, b.dataset.cmdedit); renderTwitch(); $('#cmdform').scrollIntoView({ behavior: 'smooth', block: 'center' });
  }));
  document.querySelectorAll('[data-timeredit]').forEach((b) => b.addEventListener('click', () => {
    tw.editTimer = byId(tw.data.timers, b.dataset.timeredit); renderTwitch(); $('#timerform').scrollIntoView({ behavior: 'smooth', block: 'center' });
  }));
  document.querySelectorAll('[data-cmddel]').forEach((b) => b.addEventListener('click', () => {
    const c = byId(tw.data.commands, b.dataset.cmddel);
    if (confirm(`Delete !${c.name}?`)) twDo({ action: 'cmd_delete', id: c.id }, `!${c.name} deleted.`);
  }));
  document.querySelectorAll('[data-timerdel]').forEach((b) => b.addEventListener('click', () => {
    if (confirm('Delete this timed message?')) twDo({ action: 'timer_delete', id: +b.dataset.timerdel }, 'Timed message deleted.');
  }));
  document.querySelectorAll('[data-timersend]').forEach((b) => b.addEventListener('click', () => {
    b.disabled = true; twDo({ action: 'timer_send', id: +b.dataset.timersend }, 'Sent to your chat.');
  }));
  document.querySelectorAll('[data-cmdtoggle]').forEach((i) => i.addEventListener('change', () =>
    twDo({ action: 'cmd_toggle', id: +i.dataset.cmdtoggle, enabled: i.checked })));
  document.querySelectorAll('[data-timertoggle]').forEach((i) => i.addEventListener('change', () =>
    twDo({ action: 'timer_toggle', id: +i.dataset.timertoggle, enabled: i.checked })));
  document.querySelectorAll('[data-builtin]').forEach((i) => i.addEventListener('change', () =>
    twDo({ action: 'builtin', key: i.dataset.builtin, on: i.checked }, `!${i.dataset.builtin} switched ${i.checked ? 'on' : 'off'}.`)));
}

twitchSidebar();

// Split the sections between the two columns (keeping their order) so both end at about the same height.
function balanceCols() {
  const box = document.querySelector('.tw-cols[data-balance]');
  if (!box) return;
  const [left, right] = box.querySelectorAll(':scope > .tw-col');
  const cards = [...left.children, ...right.children];
  cards.forEach((c, i) => { if (!c.dataset.ord) c.dataset.ord = i; });
  cards.sort((a, b) => a.dataset.ord - b.dataset.ord);
  const twoCols = getComputedStyle(box).gridTemplateColumns.split(' ').length > 1;
  if (!twoCols) { cards.forEach((c) => left.appendChild(c)); return; }
  const gap = parseFloat(getComputedStyle(left).rowGap) || 18;
  const h = cards.map((c) => c.getBoundingClientRect().height);
  // try every way to share the sections out (there are only a few) and keep the most even one
  let best = 1, bestDiff = Infinity;
  for (let m = 1; m < (1 << cards.length) - 1; m++) {
    if (!(m & 1)) continue;                                       // the first section always starts on the left
    let l = 0, r = 0, nl = 0, nr = 0;
    h.forEach((x, i) => { if (m & (1 << i)) { l += x; nl++; } else { r += x; nr++; } });
    const diff = Math.abs((l + gap * (nl - 1)) - (r + gap * Math.max(0, nr - 1)));
    if (diff < bestDiff - 1) { bestDiff = diff; best = m; }
  }
  cards.forEach((c, i) => ((best & (1 << i)) ? left : right).appendChild(c));
}
let balanceTimer;
window.addEventListener('resize', () => { clearTimeout(balanceTimer); balanceTimer = setTimeout(balanceCols, 150); });
