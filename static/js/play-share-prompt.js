/**
 * Pós-Modo Tocar: cifra real? CSAT → share. Só demo? manda buscar a música do ensaio.
 * CSAT: 1× por conta (servidor). Share: cooldown local 7d após ~45s no palco.
 * API: SetSyncPlayShare.tryExit(url)
 */
(function (global) {
  'use strict';

  var STORAGE_KEY = 'setsync.play.sharePrompt.v1';
  var MIN_MS = 90 * 1000;
  var COOLDOWN_MS = 7 * 24 * 60 * 60 * 1000;
  var started = Date.now();
  var pendingExit = null;
  var csatDone = false;

  function readBoot() {
    if (global.SetSyncPlayBoot && global.SetSyncPlayBoot.readBootConfig) {
      return global.SetSyncPlayBoot.readBootConfig('play-boot-config') || {};
    }
    var el = document.getElementById('play-boot-config');
    if (!el) return {};
    try {
      return JSON.parse(el.textContent || '{}') || {};
    } catch (e) {
      return {};
    }
  }

  function canShowShare() {
    try {
      var raw = localStorage.getItem(STORAGE_KEY);
      if (!raw) return true;
      var t = parseInt(raw, 10);
      if (!t) return true;
      return Date.now() - t > COOLDOWN_MS;
    } catch (e) {
      return true;
    }
  }

  function markShareShown() {
    try {
      localStorage.setItem(STORAGE_KEY, String(Date.now()));
    } catch (e) {}
  }

  function escAttr(s) {
    return String(s == null ? '' : s)
      .replace(/&/g, '&amp;')
      .replace(/</g, '&lt;')
      .replace(/>/g, '&gt;')
      .replace(/"/g, '&quot;')
      .replace(/'/g, '&#39;');
  }

  function safeUrl(u, fallback) {
    var s = String(u || '').trim();
    if (s && ((s.charAt(0) === '/' && s.indexOf('//') !== 0) || /^https?:\/\//i.test(s))) {
      return s;
    }
    return fallback || '/';
  }

  function waUrl(text) {
    return 'https://wa.me/?text=' + encodeURIComponent(text);
  }

  function postJson(url, body) {
    var headers = { 'Content-Type': 'application/json', Accept: 'application/json' };
    if (global.csrfToken) headers['X-CSRFToken'] = global.csrfToken;
    return fetch(url, {
      method: 'POST',
      credentials: 'same-origin',
      headers: headers,
      body: JSON.stringify(body || {}),
    }).catch(function () {});
  }

  function buildCsatOverlay(boot) {
    var existing = document.getElementById('play-csat-prompt');
    if (existing) return existing;

    var root = document.createElement('div');
    root.id = 'play-csat-prompt';
    root.className = 'play-share-prompt';
    root.setAttribute('role', 'dialog');
    root.setAttribute('aria-modal', 'true');
    root.setAttribute('aria-labelledby', 'play-csat-title');
    root.innerHTML =
      '<div class="play-share-card">' +
      '<button type="button" class="play-share-close" aria-label="Fechar" data-csat-skip>&times;</button>' +
      '<p class="play-share-kicker">Feedback rápido</p>' +
      '<h2 id="play-csat-title">Como foi o ensaio com o Uníssono hoje?</h2>' +
      '<p class="play-share-lead">Uma resposta — leva 2 segundos.</p>' +
      '<div class="play-share-actions">' +
      '<button type="button" class="btn btn-primary" data-csat="excelente">Excelente</button>' +
      '<button type="button" class="btn btn-outline-secondary" data-csat="problemas">Teve problemas</button>' +
      '<button type="button" class="btn btn-outline-secondary" data-csat="nao_usei">Não usei de verdade</button>' +
      '</div>' +
      '<button type="button" class="play-share-skip" data-csat-skip>Pular</button>' +
      '</div>';

    document.body.appendChild(root);

    function finishCsat(answer) {
      csatDone = true;
      var url = boot.playCsatUrl || '/ajuda/play-csat';
      if (answer) postJson(url, { answer: answer });
      root.classList.remove('is-open');
      goExit(pendingExit);
    }

    root.addEventListener('click', function (e) {
      var ansBtn = e.target.closest && e.target.closest('[data-csat]');
      if (ansBtn) {
        e.preventDefault();
        finishCsat(ansBtn.getAttribute('data-csat'));
        return;
      }
      if (e.target === root || (e.target.closest && e.target.closest('[data-csat-skip]'))) {
        e.preventDefault();
        finishCsat(null);
      }
    });

    return root;
  }

  function currentSongTitle(boot) {
    var el = document.getElementById('bar-title');
    var fromDom = el && String(el.textContent || '').trim();
    return fromDom || boot.shareSongTitle || 'essa música';
  }

  function buildShareOverlay(boot) {
    var existing = document.getElementById('play-share-prompt');
    if (existing) return existing;

    var song = currentSongTitle(boot);
    var bandName = boot.bandName || '';
    var inviteUrl = boot.bandInviteUrl || '';
    var siteUrl = boot.siteUrl || 'https://unissono.app';
    var link = inviteUrl || siteUrl;
    var where = bandName ? ' da banda "' + bandName + '"' : '';
    var inviteMsg =
      'Toquei "' +
      song +
      '" no Uníssono no ensaio' +
      where +
      '. Entra no palco (mesmo tom, cifra na tela): ' +
      link;

    var root = document.createElement('div');
    root.id = 'play-share-prompt';
    root.className = 'play-share-prompt';
    root.setAttribute('role', 'dialog');
    root.setAttribute('aria-modal', 'true');
    root.setAttribute('aria-labelledby', 'play-share-title');
    root.innerHTML =
      '<div class="play-share-card">' +
      '<button type="button" class="play-share-close" aria-label="Fechar" data-share-skip>&times;</button>' +
      '<p class="play-share-kicker">Próximo ensaio</p>' +
      '<h2 id="play-share-title">Manda no grupo do ensaio</h2>' +
      '<p class="play-share-lead">Um toque no WhatsApp. A banda entra no mesmo palco, no mesmo tom.</p>' +
      '<div class="play-share-actions">' +
      '<a class="btn btn-primary" data-share-go href="' +
      waUrl(inviteMsg) +
      '" target="_blank" rel="noopener">' +
      '<i class="fab fa-whatsapp me-1" aria-hidden="true"></i>Mandar no WhatsApp</a>' +
      '</div>' +
      '<button type="button" class="play-share-skip" data-share-skip>Agora não · sair</button>' +
      '</div>';

    document.body.appendChild(root);

    root.addEventListener('click', function (e) {
      if (e.target === root || (e.target.closest && e.target.closest('[data-share-skip]'))) {
        e.preventDefault();
        closeAndExit();
        return;
      }
      if (e.target.closest && e.target.closest('[data-share-go]')) {
        markShareShown();
      }
    });

    return root;
  }

  function goExit(url) {
    window.location.href = url || '/';
  }

  function closeAndExit() {
    var root = document.getElementById('play-share-prompt');
    if (root) root.classList.remove('is-open');
    goExit(pendingExit);
  }

  function continueExitFlow(boot) {
    if (canShowShare() && Date.now() - started >= MIN_MS) {
      var share = buildShareOverlay(boot);
      share.classList.add('is-open');
      markShareShown();
      return;
    }
    goExit(pendingExit);
  }

  function buildRealSongOverlay(boot) {
    var existing = document.getElementById('play-real-song-prompt');
    if (existing) return existing;

    var dest = escAttr(safeUrl(boot.realSongUrl, '/cifras/comecar'));
    var root = document.createElement('div');
    root.id = 'play-real-song-prompt';
    root.className = 'play-share-prompt';
    root.setAttribute('role', 'dialog');
    root.setAttribute('aria-modal', 'true');
    root.setAttribute('aria-labelledby', 'play-real-song-title');
    root.innerHTML =
      '<div class="play-share-card">' +
      '<p class="play-share-kicker">Isso era um exemplo</p>' +
      '<h2 id="play-real-song-title">Qual música você toca no próximo ensaio?</h2>' +
      '<p class="play-share-lead">O demo não conta. Busque ou cole a cifra de vocês — o palco abre nela agora.</p>' +
      '<div class="play-share-actions">' +
      '<a class="btn btn-primary" href="' +
      dest +
      '">Escolher minha música</a>' +
      '<a class="btn btn-outline-secondary" href="' +
      dest +
      '?pular=1">Ir ao painel</a>' +
      '</div>' +
      '</div>';
    document.body.appendChild(root);
    return root;
  }

  function installDemoBanner(boot) {
    if (!boot.showRealSongCta || document.getElementById('play-real-song-banner')) return;
    var dest = escAttr(safeUrl(boot.realSongUrl, '/cifras/comecar'));
    var banner = document.createElement('div');
    banner.id = 'play-real-song-banner';
    banner.className = 'play-real-song-banner';
    banner.setAttribute('role', 'status');
    banner.innerHTML =
      '<span><strong>Essa é um exemplo.</strong> O Uníssono cola quando você toca a cifra do seu ensaio.</span>' +
      '<a class="btn btn-sm btn-light" href="' +
      dest +
      '">Escolher minha música</a>';
    document.body.appendChild(banner);
  }

  function tryExit(exitHref) {
    var boot = readBoot();
    if (boot.showRealSongCta) {
      pendingExit = boot.realSongUrl || '/cifras/comecar';
      var overlay = buildRealSongOverlay(boot);
      overlay.classList.add('is-open');
      return true;
    }
    var dest = exitHref || boot.exitUrl || '/';
    pendingExit = dest;

    if (boot.showPlayCsat && !csatDone) {
      var csat = buildCsatOverlay(boot);
      csat.classList.add('is-open');
      return true;
    }

    if (!canShowShare() || Date.now() - started < MIN_MS) {
      goExit(dest);
      return true;
    }
    var root = buildShareOverlay(boot);
    root.classList.add('is-open');
    markShareShown();
    return true;
  }

  function install() {
    installDemoBanner(readBoot());
    document.addEventListener('click', function (e) {
      var exitBtn = e.target.closest && e.target.closest('a.pb-exit');
      if (!exitBtn) return;
      e.preventDefault();
      tryExit(exitBtn.getAttribute('href'));
    });
  }

  global.SetSyncPlayShare = { tryExit: tryExit };

  if (document.readyState === 'loading') {
    document.addEventListener('DOMContentLoaded', install);
  } else {
    install();
  }
})(window);
