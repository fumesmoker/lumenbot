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
  renderServers();
  markTw();
  history.replaceState(null, '', '/dashboard?twitch' + (channel ? '=' + encodeURIComponent(channel) : ''));
  try { tw.data = await api('/api/twitch/custom' + twQ()); renderTwitch(); }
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

const SOUND_CD = [10, 30, 60, 120, 300, 600, 1800, 3600];
const cdLabel = (s) => s < 60 ? `${s} s` : s < 3600 ? `${s / 60} min` : '1 h';

function soundCard() {
  const s = tw.data.sound;
  if (!s) return '';
  const opts = (list, cur) => list.map(([v, l]) => `<option value="${esc(v)}" ${String(v) === String(cur) ? 'selected' : ''}>${esc(l)}</option>`).join('');
  const mod = tw.data.role === 'mod';
  const status = s.obs
    ? `<span class="obs-state on">● OBS connected</span>`
    : `<span class="obs-state">○ OBS not connected</span>`;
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
        <div><label class="l">On</label><label class="switch" style="margin-top:10px"><input type="checkbox" name="enabled" ${s.enabled ? 'checked' : ''}><i></i></label></div>
      </div>
      <div class="twform-actions"><button class="btn btn-gold btn-sm" type="submit">Save</button>
        <button class="btn btn-ghost btn-sm" type="button" id="soundtest" ${s.obs ? '' : 'disabled'}>🔊 Test sound</button>
        <button class="btn btn-ghost btn-sm" type="button" id="obsrecheck">↻ Check OBS</button></div>
    </form>`;
  const pads = (s.sounds || []).length ? `<div class="pads">${s.sounds.map((x) => `<div class="pad">
      <button class="pad-play" data-soundplay="${x.n}" ${s.obs ? '' : 'disabled'} title="Play on stream"><span class="pad-n">${x.n}</span><span class="pad-name">${esc(x.name)}</span><span class="pad-len">${x.seconds ? x.seconds + ' s' : ''}</span></button>
      <button class="iconbtn pad-hear" data-soundhear="${x.n}" title="Preview here (only you hear it)" aria-label="Preview ${esc(x.name)}">🎧</button></div>`).join('')}</div>
    <p class="muted" style="font-size:12.5px;margin:10px 0 0">Click a sound to play it on stream${s.obs ? '' : ' (once OBS is connected)'}. 🎧 plays it only in your browser. In chat: <code>!playsound 7</code>.</p>` : '';
  return `<div class="card"><div class="head"><h3>🔊 Jumpscare sounds <span class="badge">${s.count} sound${s.count === 1 ? '' : 's'}</span></h3>${status}</div>
    <p class="muted" style="margin:-8px 0 16px;font-size:14px">When someone types <code>!playsound</code> in ${mod ? 'chat' : 'your chat'}, a random sound plays on stream through ${mod ? 'the streamer’s' : 'your'} OBS, with a little pop-up saying who did it.
      <code>!playsound 3</code> plays sound #3. Sounds only play while the overlay is open in OBS.</p>
    ${setup}${form}
    ${pads ? `<div class="pads-wrap"><div class="alts-h">Soundboard</div>${pads}</div>` : ''}</div>`;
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
      <p>Bot account ${esc(d.bot_login || 'LumenBot')}${d.account ? ' · League account ' + esc(d.account) : ''}${d.role === 'mod' ? ' · You’re editing as a moderator' : ' · <a href="/twitch">Channel settings</a>'}</p></div></div>
    ${d.role === 'owner' ? `<div class="card twmods"><div><b>🛡️ Let my Twitch mods manage LumenBot</b><p class="muted">Your mods sign in on this dashboard, verify with Twitch, and can edit commands, timers, built-ins and sound settings for your channel. They can’t disconnect the bot or change your League account. They can’t see your OBS overlay link.</p></div>
      <label class="switch"><input type="checkbox" id="modsmanage" ${d.mods_manage ? 'checked' : ''}><i></i></label></div>` : ''}

    <div class="card twsafe"><span class="shield">🛡️</span><div><b>Safe by default.</b> LumenBot won’t save or send slurs or hateful language, including disguised spellings.
      Everything the bot says is checked again before it’s posted, including viewer names and Riot IDs, which get masked with ***.</div></div>

    <div class="card"><div class="head"><h3>💬 Custom commands <span class="badge">${d.commands.length}/${L.commands}</span></h3></div>
      <p class="muted" style="margin:-8px 0 16px;font-size:14px">You and your mods can also type <code>!addcom !name reply</code>, <code>!editcom</code> and <code>!delcom</code> in chat. Commands made there show up here too.</p>
      <div class="twlist">${cmds}</div>${cmdForm()}</div>

    <div class="card"><div class="head"><h3>⏱ Timed messages <span class="badge">${d.timers.length}/${L.timers}</span></h3></div>
      <p class="muted" style="margin:-8px 0 16px;font-size:14px">Posted on a schedule while LumenBot is in your chat. A timer waits until chat has been active, so the bot never talks to an empty room. You and your mods can also use <code>!addtimer 15 message</code>, <code>!timers</code> and <code>!deltimer 2</code> in chat.</p>
      <div class="twlist">${timers}</div>${timerForm()}</div>

    ${soundCard()}

    <div class="card"><div class="head"><h3>⚙️ Built-in commands</h3></div>
      <p class="muted" style="margin:-8px 0 16px;font-size:14px">Switch off any LumenBot command you don’t want in your chat. Changes apply straight away.</p>
      <div class="builtins">${d.builtins.map((b) => `<label class="bi ${b.on ? 'on' : ''}"><input type="checkbox" data-builtin="${b.key}" ${b.on ? 'checked' : ''}>
        <span class="bi-top"><code>!${esc(b.key)}</code><i class="bi-sw"></i></span><span class="bi-d">${esc(b.desc)}</span></label>`).join('')}</div></div>`;
  bindTwitch();
}

async function twDo(body, okText) {
  try { await api('/api/twitch/custom', Object.assign({ channel: tw.channel }, body)); if (okText) toast(okText); tw.data = await api('/api/twitch/custom' + twQ()); renderTwitch(); return true; }
  catch (e) { toast(e.message, false); return false; }
}

function bindTwitch() {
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
      twDo({ action: 'sound_save', who: sf.who.value, cooldown: +sf.cooldown.value, enabled: sf.enabled.checked }, 'Sound settings saved.');
    });
    $('#soundtest').addEventListener('click', async (e) => {
      const b = e.currentTarget; b.disabled = true;
      try { const r = await api('/api/twitch/custom', { action: 'sound_test', channel: tw.channel }); toast(`Playing ${r.played} on stream.`); }
      catch (err) { toast(err.message, false); }
      setTimeout(() => { b.disabled = false; }, 2000);
    });
    $('#obsrecheck').addEventListener('click', async () => {
      try { tw.data = await api('/api/twitch/custom' + twQ()); renderTwitch(); toast(tw.data.sound.obs ? 'OBS is connected.' : 'OBS isn’t connected yet.', !!tw.data.sound.obs); }
      catch (err) { toast(err.message, false); }
    });
  }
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
    try { await api('/api/twitch/custom', { action: 'sound_play', n: +b.dataset.soundplay, channel: tw.channel }); toast(`Playing #${b.dataset.soundplay} on stream.`); }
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
