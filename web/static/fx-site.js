// LumenBot: which parts of the page get which interaction (see fx.js).
FX.init({
  magnetic: 'a.btn-gold.invite:not(.btn-sm), .cta-row .btn-gold',
  tilt: '.feature, .step, .cmdc',
  glide: [
    { bar: '.tabs', item: '.tab', active: '.on' },
    { bar: '.a-tabs', item: 'button', active: '.on' },
    { bar: '.seg', item: 'button', active: '.on' },
  ],
  squash: '.switch', squashThumb: 'i', squashPseudo: '::after',
  hold: [{ sel: '.btn-danger', ms: 900 }, { sel: '[data-unlink], #unlink, [data-act=leave_guild], [data-act=pause_twitch]', ms: 900 }],
  progress: '#savechan, #savewho, #savemodes, .twform-actions .btn-gold, #refresh, .settings .btn-gold',
  search: '#q',
  menus: '.modal > .box',
  skeleton: 'img',
  handoff: '#view, #panel, #servers, main',
});
