'use strict';

const preloader = document.getElementById('preloader');
let preloaderDismissScheduled = false;

function beginPreloaderDismissal() {
  if (!preloader || preloader.hidden || preloader.classList.contains('preloader--hidden')) return;

  // A scrollbar or a font swap can reflow long guides after the first paint.
  alignInitialFragment();
  preloader.setAttribute('aria-busy', 'false');
  preloader.setAttribute('aria-hidden', 'true');
  preloader.classList.add('preloader--hidden');

  if (reducedMotion.matches) {
    preloader.hidden = true;
    return;
  }

  let finishTimer = 0;
  const finish = () => {
    window.clearTimeout(finishTimer);
    preloader.removeEventListener('transitionend', handleTransitionEnd);
    preloader.hidden = true;
  };
  const handleTransitionEnd = (event) => {
    if (event.target === preloader && event.propertyName === 'opacity') finish();
  };

  preloader.addEventListener('transitionend', handleTransitionEnd);
  finishTimer = window.setTimeout(finish, 360);
}

function dismissPreloader() {
  if (!preloader || preloaderDismissScheduled || preloader.hidden) return;
  preloaderDismissScheduled = true;

  window.clearTimeout(window.__fbchatDocsPreloaderTimeout);
  const startedAt = Number(window.__fbchatDocsPreloaderStartedAt);
  const elapsed = Number.isFinite(startedAt) ? performance.now() - startedAt : 640;
  const delay = reducedMotion.matches ? 0 : Math.max(0, 640 - elapsed);
  window.setTimeout(beginPreloaderDismissal, delay);
}

window.addEventListener('load', dismissPreloader, { once: true });
window.addEventListener('pageshow', dismissPreloader, { once: true });

const root = document.documentElement;
const body = document.body;
const sidebar = document.getElementById('sidebar');
const sidebarOverlay = document.getElementById('sidebarOverlay');
const menuBtn = document.getElementById('menuBtn');
const themeToggle = document.getElementById('themeToggle');
const langToggle = document.getElementById('langToggle');
const searchInput = document.getElementById('searchInput');
const searchResults = document.getElementById('searchResults');
const backToTop = document.getElementById('backToTop');
const readingProgress = document.getElementById('readingProgress');
const navLinks = [...document.querySelectorAll('.sidebar__link[data-nav-section]')];
const sections = [...document.querySelectorAll('.doc-section')];
const reducedMotion = window.matchMedia('(prefers-reduced-motion: reduce)');
const mobile = window.matchMedia('(max-width: 820px)');
const lang = root.lang;

const uiText = {
  vi: {
    copy: 'Sao chép',
    copyAria: 'Sao chép đoạn mã',
    copied: 'Đã sao chép',
    copyFailed: 'Không thể sao chép',
    headingLink: 'Liên kết đến',
    searchEmpty: 'Không tìm thấy mục phù hợp.',
    offline: 'Chưa có dữ liệu',
    themeAction: 'bấm để đổi',
    themes: {
      system: ['◐', 'Giao diện theo hệ thống'],
      light: ['☀', 'Giao diện sáng'],
      dark: ['☾', 'Giao diện tối'],
    },
  },
  en: {
    copy: 'Copy',
    copyAria: 'Copy code',
    copied: 'Copied',
    copyFailed: 'Could not copy',
    headingLink: 'Link to',
    searchEmpty: 'No matching section found.',
    offline: 'Unavailable',
    themeAction: 'click to change',
    themes: {
      system: ['◐', 'System theme'],
      light: ['☀', 'Light theme'],
      dark: ['☾', 'Dark theme'],
    },
  },
};

function formatNumber(value) {
  return new Intl.NumberFormat(lang === 'en' ? 'en-US' : 'vi-VN').format(value);
}

function savePreference(key, value) {
  try {
    localStorage.setItem(key, value);
  } catch (_) {
    // The page still works when storage is disabled; the preference is simply not persisted.
  }
}

function normalizeText(value) {
  return String(value || '')
    .normalize('NFD')
    .replace(/[\u0300-\u036f]/g, '')
    .toLowerCase()
    .replace(/đ/g, 'd')
    .replace(/\s+/g, ' ')
    .trim();
}

function openSidebar() {
  sidebar.inert = false;
  sidebar.classList.add('open');
  sidebarOverlay.classList.add('open');
  menuBtn.setAttribute('aria-expanded', 'true');
  body.style.overflow = 'hidden';
}

function closeSidebar() {
  sidebar.inert = mobile.matches;
  sidebar.classList.remove('open');
  sidebarOverlay.classList.remove('open');
  menuBtn.setAttribute('aria-expanded', 'false');
  body.style.overflow = '';
}

menuBtn.addEventListener('click', () => {
  if (sidebar.classList.contains('open')) closeSidebar();
  else openSidebar();
});

sidebarOverlay.addEventListener('click', closeSidebar);
closeSidebar();
mobile.addEventListener('change', closeSidebar);

navLinks.forEach((link) => {
  link.addEventListener('click', () => {
    setActiveSection(link.dataset.navSection);
    if (mobile.matches) closeSidebar();
  });
});

window.addEventListener('resize', scheduleScrollUpdate);

const themeOrder = ['system', 'light', 'dark'];

function getSavedTheme() {
  try {
    const value = localStorage.getItem('fbchat-docs-theme');
    return themeOrder.includes(value) ? value : 'light';
  } catch (_) {
    return 'light';
  }
}

function applyTheme(theme) {
  const safeTheme = themeOrder.includes(theme) ? theme : 'light';
  root.dataset.theme = safeTheme;
  const text = uiText[lang];
  const [icon, label] = text.themes[safeTheme];
  themeToggle.textContent = icon;
  themeToggle.title = `${label} - ${text.themeAction}`;
  themeToggle.setAttribute('aria-label', themeToggle.title);
  savePreference('fbchat-docs-theme', safeTheme);
}

applyTheme(getSavedTheme());

themeToggle.addEventListener('click', () => {
  const current = themeOrder.indexOf(root.dataset.theme);
  const next = themeOrder[(current + 1) % themeOrder.length];
  applyTheme(next);
});

// A topic or panel is a more stable reading position than a page-wide pixel offset.
function readingTarget() {
  const current = document.getElementById(activeSectionId);
  if (!current) return null;
  const offset = getScrollSpyOffset();
  const headings = current.querySelectorAll('.topic > :is(h2, h3), details, [role="tabpanel"]:not([hidden])');
  let target = current;
  for (const node of headings) {
    if (node.getBoundingClientRect().top > offset) break;
    target = node;
  }
  return target;
}

let lastSelection = null;
document.addEventListener('toggle', (event) => {
  if (event.target.matches('details[open]')) lastSelection = event.target;
  scheduleScrollUpdate();
}, true);

// Keep a panel chosen lower in the viewport when switching languages.
langToggle.addEventListener('click', () => {
  let target = readingTarget();
  if (lastSelection?.matches('details[open], [role="tabpanel"]:not([hidden])')) {
    const rect = lastSelection.getBoundingClientRect();
    if (rect.bottom > headerElement.offsetHeight && rect.top < window.innerHeight) {
      target = lastSelection;
    }
  }
  if (target?.matches('details:not([open])')) target = target.closest('section');
  langToggle.hash = target?.id || '';
  savePreference('fbchat-docs-lang', langToggle.hreflang);
});

const starProgress = document.getElementById('starProgress');
const starProgressFill = document.getElementById('starProgressFill');
const starProgressPercent = document.getElementById('starProgressPercent');
const starCountCurrent = document.getElementById('starCountCurrent');
const starCountTarget = document.getElementById('starCountTarget');
const starProgressTrack = document.querySelector('.star-progress__track');
const starTarget = 200;
const starCacheKey = 'fbchatv2:stars';
const starCacheTtl = 10 * 60 * 1000;

function renderStarProgress(stars) {
  if (!starProgress || !starProgressFill || !starProgressPercent || !starCountCurrent || !starCountTarget || !starProgressTrack) return;
  const safeStars = Number.isFinite(stars) ? Math.max(0, Math.round(stars)) : 0;
  const percent = Math.min(100, (safeStars / starTarget) * 100);
  starProgressFill.style.width = `${percent.toFixed(2)}%`;
  starProgressPercent.textContent = `${Math.round(percent)}%`;
  starCountCurrent.textContent = formatNumber(safeStars);
  starCountCurrent.classList.remove('skeleton');
  starCountTarget.textContent = formatNumber(starTarget);
  starProgressTrack.setAttribute('aria-valuemax', String(starTarget));
  starProgressTrack.setAttribute('aria-valuenow', String(Math.min(safeStars, starTarget)));
  starProgress.classList.remove('star-progress--offline', 'star-progress--updated');
  void starProgress.offsetWidth;
  starProgress.classList.add('star-progress--updated');
  window.setTimeout(() => starProgress.classList.remove('star-progress--updated'), 650);
}

function readStarCache() {
  try {
    const cached = JSON.parse(localStorage.getItem(starCacheKey));
    if (!cached || !Number.isFinite(cached.stars) || !Number.isFinite(cached.timestamp)) return null;
    return cached;
  } catch (_) {
    return null;
  }
}

function writeStarCache(stars) {
  try {
    localStorage.setItem(starCacheKey, JSON.stringify({ stars, timestamp: Date.now() }));
  } catch (_) {
    // A blocked cache only causes another fetch on the next page load.
  }
}

async function loadGithubStars() {
  if (!starProgress) return;
  const cached = readStarCache();
  if (cached) {
    renderStarProgress(cached.stars);
    if (Date.now() - cached.timestamp < starCacheTtl) return;
  }

  const controller = typeof AbortController === 'function' ? new AbortController() : null;
  const timeout = controller ? window.setTimeout(() => controller.abort(), 6000) : null;
  try {
    const response = await fetch('https://api.github.com/repos/m008v/fbchat-v2', {
      headers: { Accept: 'application/vnd.github+json' },
      signal: controller ? controller.signal : undefined,
      cache: 'no-store',
    });
    if (!response.ok) throw new Error(`GitHub API ${response.status}`);
    const payload = await response.json();
    const stars = Number(payload.stargazers_count);
    if (!Number.isFinite(stars)) throw new Error('GitHub API trả dữ liệu không hợp lệ');
    writeStarCache(stars);
    renderStarProgress(stars);
  } catch (_) {
    if (!cached) {
      starProgressPercent.textContent = uiText[lang].offline;
      starCountCurrent.textContent = '–';
      starProgress.classList.add('star-progress--offline');
    }
  } finally {
    if (timeout) window.clearTimeout(timeout);
  }
}

void loadGithubStars();

function fallbackCopy(text) {
  const textarea = document.createElement('textarea');
  textarea.value = text;
  textarea.setAttribute('readonly', '');
  textarea.style.position = 'fixed';
  textarea.style.opacity = '0';
  body.appendChild(textarea);
  textarea.select();
  const copied = document.execCommand('copy');
  textarea.remove();
  return copied;
}

async function copyText(text) {
  if (navigator.clipboard && window.isSecureContext) {
    await navigator.clipboard.writeText(text);
    return true;
  }
  return fallbackCopy(text);
}

function enhanceCodeBlocks() {
  document.querySelectorAll('pre[data-lang]').forEach((pre) => {
    if (pre.parentElement.classList.contains('code-block')) return;

    const wrapper = document.createElement('div');
    wrapper.className = 'code-block';
    const header = document.createElement('div');
    header.className = 'code-block__header';

    const dots = document.createElement('span');
    dots.className = 'code-block__dots';
    dots.setAttribute('aria-hidden', 'true');
    dots.innerHTML = '<i></i><i></i><i></i>';

    const language = document.createElement('span');
    language.textContent = pre.dataset.lang || 'code';

    const copyButton = document.createElement('button');
    copyButton.className = 'code-block__copy';
    copyButton.type = 'button';
    copyButton.textContent = uiText[lang].copy;
    copyButton.setAttribute('aria-label', uiText[lang].copyAria);

    pre.parentNode.insertBefore(wrapper, pre);
    wrapper.appendChild(header);
    wrapper.appendChild(pre);
    header.appendChild(dots);
    header.appendChild(language);
    header.appendChild(copyButton);

    copyButton.addEventListener('click', async () => {
      const code = pre.querySelector('code');
      try {
        const copied = await copyText((code || pre).textContent);
        if (!copied) throw new Error('copy command failed');
        copyButton.textContent = uiText[lang].copied;
        copyButton.classList.add('copied');
      } catch (_) {
        copyButton.textContent = uiText[lang].copyFailed;
      }
      window.setTimeout(() => {
        copyButton.textContent = uiText[lang].copy;
        copyButton.classList.remove('copied');
      }, 1800);
    });
  });
}

function setupTabs() {
  document.querySelectorAll('[data-tabs]').forEach((group) => {
    const buttons = [...group.querySelectorAll('[role="tab"][data-tab]')];
    if (!buttons.length) return;

    function activate(button) {
      buttons.forEach((item) => {
        const isActive = item === button;
        const panel = group.querySelector(`#${item.dataset.tab}`);
        item.setAttribute('aria-selected', String(isActive));
        item.tabIndex = isActive ? 0 : -1;
        if (panel) panel.hidden = !isActive;
      });
    }

    function select(button) {
      activate(button);
      lastSelection = document.getElementById(button.dataset.tab);
      button.scrollIntoView({ block: 'nearest', inline: 'nearest', behavior: 'instant' });
      scheduleScrollUpdate();
    }

    buttons.forEach((button, index) => {
      button.addEventListener('click', () => select(button));
      button.addEventListener('keydown', (event) => {
        if (!['ArrowLeft', 'ArrowRight', 'Home', 'End'].includes(event.key)) return;
        event.preventDefault();
        let nextIndex = index;
        if (event.key === 'ArrowRight') nextIndex = (index + 1) % buttons.length;
        if (event.key === 'ArrowLeft') nextIndex = (index - 1 + buttons.length) % buttons.length;
        if (event.key === 'Home') nextIndex = 0;
        if (event.key === 'End') nextIndex = buttons.length - 1;
        select(buttons[nextIndex]);
        buttons[nextIndex].focus({ preventScroll: true });
      });
    });

    activate(buttons.find((button) => button.getAttribute('aria-selected') === 'true') || buttons[0]);
  });
}

function addHeadingAnchors() {
  document.querySelectorAll('.doc-section h2[id], .doc-section h3[id]').forEach(heading => {
    const anchor = document.createElement('a');
    anchor.className = 'heading-anchor';
    anchor.href = '#' + heading.id;
    anchor.textContent = '#';
    anchor.setAttribute('aria-label', uiText[lang].headingLink + ' ' + heading.textContent);
    heading.appendChild(anchor);
  });
}

// Index hidden panels separately so a result can reveal the matching example.
function searchEntry(node, id, title) {
  const content = [...node.children].filter(el => !el.matches('.tabs, .topic, .accordion'));
  const summary = node.querySelector('p')?.textContent.trim().replace(/\s+/g, ' ') || '';
  return {
    id, title,
    summary: summary.length > 120 ? summary.slice(0, 117) + '…' : summary,
    titleText: normalizeText(title),
    text: normalizeText([title, id, ...content.map(el => el.textContent)].join(' ')),
  };
}

const searchIndex = sections.flatMap(section => {
  const title = section.querySelector('h1, h2').textContent.trim();
  const entries = [searchEntry(section, section.id, title)];
  for (const node of section.querySelectorAll('.topic, details[id]')) {
    const heading = node.querySelector('h2, h3, summary');
    const name = heading.textContent.trim();
    entries.push(searchEntry(node, node.id || heading.id, name));
    for (const panel of node.querySelectorAll('[role="tabpanel"]')) {
      const tab = document.getElementById(panel.getAttribute('aria-labelledby'));
      entries.push(searchEntry(panel, panel.id, name + ' · ' + tab.textContent.trim()));
    }
  }
  return entries;
});

let selectedSearchIndex = -1;

function clearSearch() {
  searchInput.value = '';
  searchResults.hidden = true;
  searchResults.replaceChildren();
  selectedSearchIndex = -1;
}

function renderSearch(query) {
  const normalized = normalizeText(query);
  searchResults.replaceChildren();
  selectedSearchIndex = -1;

  if (!normalized) {
    searchResults.hidden = true;
    return;
  }

  const words = normalized.split(' ').filter(Boolean);
  const matches = searchIndex
    .filter(item => words.every(word => item.text.includes(word)))
    .map(item => {
      const score = (item.titleText.includes(normalized) ? 20 : 0)
        + words.filter(word => item.titleText.includes(word)).length;
      return { ...item, score };
    })
    .sort((a, b) => b.score - a.score)
    .slice(0, 8);

  if (!matches.length) {
    const empty = document.createElement('div');
    empty.className = 'search-results__empty';
    empty.textContent = uiText[lang].searchEmpty;
    searchResults.appendChild(empty);
    searchResults.hidden = false;
    return;
  }

  matches.forEach((item) => {
    const link = document.createElement('a');
    link.href = `#${item.id}`;
    const title = document.createElement('strong');
    const summary = document.createElement('span');
    title.textContent = item.title;
    summary.textContent = item.summary;
    link.append(title, summary);
    link.addEventListener('click', () => {
      clearSearch();
      if (mobile.matches) closeSidebar();
    });
    searchResults.appendChild(link);
  });
  searchResults.hidden = false;
}

searchInput.addEventListener('input', (event) => renderSearch(event.target.value));
searchInput.addEventListener('focus', () => renderSearch(searchInput.value));

searchInput.addEventListener('keydown', (event) => {
  const results = [...searchResults.querySelectorAll('a')];
  if (!results.length) return;
  if (event.key === 'ArrowDown') {
    event.preventDefault();
    selectedSearchIndex = (selectedSearchIndex + 1) % results.length;
  } else if (event.key === 'ArrowUp') {
    event.preventDefault();
    selectedSearchIndex = (selectedSearchIndex - 1 + results.length) % results.length;
  } else if (event.key === 'Enter') {
    event.preventDefault();
    results[Math.max(0, selectedSearchIndex)].click();
    return;
  } else {
    return;
  }
  results.forEach((item, index) => item.setAttribute('aria-selected', String(index === selectedSearchIndex)));
  results[selectedSearchIndex].scrollIntoView({ block: 'nearest' });
});

document.addEventListener('click', (event) => {
  if (!event.target.closest('.search-bar') && !event.target.closest('.search-results')) {
    searchResults.hidden = true;
  }
});

document.addEventListener('keydown', (event) => {
  if ((event.ctrlKey || event.metaKey) && event.key.toLowerCase() === 'k') {
    event.preventDefault();
    if (mobile.matches) openSidebar();
    searchInput.focus();
    searchInput.select();
  }
  if (event.key === 'Escape') {
    const wasOpen = sidebar.classList.contains('open');
    clearSearch();
    searchInput.blur();
    closeSidebar();
    if (wasOpen) menuBtn.focus();
  }
});

let activeSectionId = '';

function syncSidebarScroll(activeLink) {
  if (!sidebar || !activeLink || sidebar.scrollHeight <= sidebar.clientHeight) return;
  const sidebarRect = sidebar.getBoundingClientRect();
  const linkRect = activeLink.getBoundingClientRect();
  const padding = 16;
  if (linkRect.top < sidebarRect.top + padding) {
    sidebar.scrollTop -= (sidebarRect.top + padding) - linkRect.top;
  } else if (linkRect.bottom > sidebarRect.bottom - padding) {
    sidebar.scrollTop += linkRect.bottom - (sidebarRect.bottom - padding);
  }
}

function setActiveSection(sectionId) {
  if (!sectionId || sectionId === activeSectionId) return;
  activeSectionId = sectionId;
  let activeLink = null;
  navLinks.forEach((link) => {
    const active = link.dataset.navSection === sectionId;
    link.classList.toggle('active', active);
    if (active) {
      link.setAttribute('aria-current', 'location');
      activeLink = link;
    } else {
      link.removeAttribute('aria-current');
    }
  });
  syncSidebarScroll(activeLink);
}

const headerElement = document.getElementById('header');
const scrollSpyTargets = navLinks
  .map((link) => {
    const id = link.dataset.navSection;
    const element = id ? document.getElementById(id) : null;
    return element ? { id, element } : null;
  })
  .filter(Boolean);

function getScrollSpyOffset() {
  const headerHeight = headerElement && headerElement.offsetHeight ? headerElement.offsetHeight : 60;
  return headerHeight + Math.min(120, Math.round(window.innerHeight * 0.16));
}

function updateActiveNav() {
  if (!scrollSpyTargets.length) return;
  const threshold = getScrollSpyOffset();
  let currentId = scrollSpyTargets[0].id;

  for (let index = 0; index < scrollSpyTargets.length; index += 1) {
    const { id, element } = scrollSpyTargets[index];
    if (element.getBoundingClientRect().top <= threshold) {
      currentId = id;
    }
  }

  const scrollTop = window.scrollY || document.documentElement.scrollTop;
  const docHeight = document.documentElement.scrollHeight;
  if (scrollTop > 0 && docHeight > 0 && scrollTop + window.innerHeight >= docHeight - 4) {
    currentId = scrollSpyTargets[scrollSpyTargets.length - 1].id;
  }

  setActiveSection(currentId);
}

let position = null;
function updateScrollUI() {
  // The same scrollY can land several chapters away after a phone rotates.
  if (position && position.width !== window.innerWidth && position.node.isConnected) {
    const rect = position.node.getBoundingClientRect();
    if (rect.height > 0) {
      window.scrollBy({ top: rect.top - position.top, behavior: 'instant' });
    }
  }
  const scrollTop = window.scrollY || document.documentElement.scrollTop;
  const total = document.documentElement.scrollHeight - window.innerHeight;
  const percent = total > 0 ? Math.min(100, Math.max(0, (scrollTop / total) * 100)) : 0;
  readingProgress.style.width = `${percent.toFixed(2)}%`;
  backToTop.classList.toggle('visible', scrollTop > 650);
  updateActiveNav();
  const node = readingTarget();
  position = node && { node, top: node.getBoundingClientRect().top, width: window.innerWidth };
}

let scrollFrame = 0;
function scheduleScrollUpdate() {
  if (scrollFrame) return;
  scrollFrame = window.requestAnimationFrame(() => {
    updateScrollUI();
    scrollFrame = 0;
  });
}

function syncSectionFromHash() {
  if (!location.hash) return;
  let fragment;
  try {
    fragment = decodeURIComponent(location.hash.slice(1));
  } catch {
    return; // Ignore malformed percent escapes in an incoming link.
  }
  const original = document.getElementById(fragment);
  const target = original?.dataset.target ? document.getElementById(original.dataset.target) : original;
  if (!target) return;
  position = null;
  const details = target.closest('details');
  if (details) details.open = true;
  const tab = target.closest('[role="tab"]');
  const panel = target.closest('[role="tabpanel"]');
  if (tab && tab.getAttribute('aria-selected') !== 'true') tab.click();
  if (panel?.hidden) document.getElementById(panel.id + '-tab')?.click();
  const destination = target.closest('.tabs') || target;
  destination.scrollIntoView({ block: 'start', behavior: 'instant' });
  const section = target.closest('.doc-section');
  if (section) setActiveSection(section.id);
  scheduleScrollUpdate();
}

window.addEventListener('scroll', scheduleScrollUpdate, { passive: true });
window.addEventListener('hashchange', syncSectionFromHash);
// A second click on the same fragment won't trigger hashchange.
document.addEventListener('click', (event) => {
  const link = event.target.closest('a[href^="#"]');
  if (link && link.hash === location.hash && !event.defaultPrevented &&
      !event.ctrlKey && !event.metaKey && !event.shiftKey && !event.altKey) {
    event.preventDefault();
    syncSectionFromHash();
  }
}, true);

backToTop.addEventListener('click', () => {
  window.scrollTo({ top: 0, behavior: reducedMotion.matches ? 'auto' : 'smooth' });
});

document.getElementById('year').textContent = new Date().getFullYear();
enhanceCodeBlocks();
setupTabs();
addHeadingAnchors();
updateScrollUI();

let initialFragment = location.hash;
function alignInitialFragment() {
  if (initialFragment && location.hash === initialFragment) syncSectionFromHash();
}

if (initialFragment) {
  // Never pull readers back once they interact, navigate or restore a cached page.
  const cancel = () => { initialFragment = ''; };
  for (const type of ['pointerdown', 'wheel', 'keydown', 'hashchange', 'pagehide']) {
    window.addEventListener(type, cancel, { once: true, passive: true });
  }
  alignInitialFragment();
  window.addEventListener('pageshow', (event) => {
    if (!event.persisted) window.requestAnimationFrame(alignInitialFragment);
  }, { once: true });
}

dismissPreloader();
