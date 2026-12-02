'use strict';

const preloader = document.getElementById('preloader');
let preloaderDismissScheduled = false;

function beginPreloaderDismissal() {
  if (!preloader || preloader.hidden || preloader.classList.contains('preloader--hidden')) return;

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
let searchReady = false;

const uiText = {
  vi: {
    copy: 'Sao chép',
    copyAria: 'Sao chép đoạn mã',
    copied: 'Đã sao chép',
    copyFailed: 'Không thể sao chép',
    headingLink: 'Liên kết đến',
    searchEmpty: 'Không tìm thấy mục phù hợp.',
    switchLanguage: 'Đổi sang tiếng Anh',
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
    switchLanguage: 'Switch to Vietnamese',
    themeAction: 'click to change',
    themes: {
      system: ['◐', 'System theme'],
      light: ['☀', 'Light theme'],
      dark: ['☾', 'Dark theme'],
    },
  },
};

function getCurrentLang() {
  return root.lang === 'en' ? 'en' : 'vi';
}

function getLocalizedRawText(element, lang = getCurrentLang()) {
  if (!element) return '';
  const clone = element.cloneNode(true);
  const hiddenLang = lang === 'en' ? 'vi' : 'en';
  clone.querySelectorAll(`.${hiddenLang}, .heading-anchor`).forEach((node) => node.remove());
  return clone.textContent;
}

function getLocalizedText(element, lang = getCurrentLang()) {
  return getLocalizedRawText(element, lang).replace(/\s+/g, ' ').trim();
}

function formatNumber(value, lang = getCurrentLang()) {
  return new Intl.NumberFormat(lang === 'en' ? 'en-US' : 'vi-VN').format(value);
}

function updateLocalizedAttributes(lang) {
  ['aria-label', 'placeholder', 'content'].forEach((attribute) => {
    document.querySelectorAll(`[data-${attribute}-vi][data-${attribute}-en]`).forEach((element) => {
      element.setAttribute(attribute, element.getAttribute(`data-${attribute}-${lang}`));
    });
  });

  const title = document.querySelector('title[data-title-vi][data-title-en]');
  if (title) title.textContent = title.getAttribute(`data-title-${lang}`);

  document.querySelectorAll('[data-text-vi][data-text-en]').forEach((element) => {
    element.textContent = element.getAttribute(`data-text-${lang}`);
  });

  document.querySelectorAll('[data-number-value]').forEach((element) => {
    const value = Number(element.dataset.numberValue);
    if (Number.isFinite(value)) element.textContent = formatNumber(value, lang);
  });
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
    .replace(/\s+/g, ' ')
    .trim();
}

function openSidebar() {
  sidebar.classList.add('open');
  sidebarOverlay.classList.add('open');
  menuBtn.setAttribute('aria-expanded', 'true');
  body.style.overflow = 'hidden';
}

function closeSidebar() {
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

navLinks.forEach((link) => {
  link.addEventListener('click', () => {
    if (window.innerWidth <= 820) closeSidebar();
  });
});

window.addEventListener('resize', () => {
  if (window.innerWidth > 820) closeSidebar();
});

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
  const text = uiText[getCurrentLang()];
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

function getSavedLang() {
  try {
    return localStorage.getItem('fbchat-docs-lang') === 'en' ? 'en' : 'vi';
  } catch (_) {
    return 'vi';
  }
}

function applyLang(lang) {
  const safeLang = lang === 'en' ? 'en' : 'vi';
  root.lang = safeLang;
  if (langToggle) {
    langToggle.textContent = safeLang === 'vi' ? 'EN' : 'VI';
    langToggle.title = uiText[safeLang].switchLanguage;
    langToggle.setAttribute('aria-label', langToggle.title);
  }
  updateLocalizedAttributes(safeLang);
  applyTheme(root.dataset.theme);
  savePreference('fbchat-docs-lang', safeLang);
  if (searchReady && searchInput.value.trim()) renderSearch(searchInput.value);
}

applyLang(getSavedLang());

if (langToggle) {
  langToggle.addEventListener('click', () => {
    applyLang(root.lang === 'vi' ? 'en' : 'vi');
  });
}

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
  starCountCurrent.dataset.numberValue = String(safeStars);
  starCountCurrent.textContent = formatNumber(safeStars);
  starCountCurrent.classList.remove('skeleton');
  starCountTarget.dataset.numberValue = String(starTarget);
  starCountTarget.textContent = formatNumber(starTarget);
  starProgressTrack.setAttribute('aria-valuemax', String(starTarget));
  starProgressTrack.setAttribute('aria-valuenow', String(safeStars));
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
      renderStarProgress(0);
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
    copyButton.dataset.textVi = uiText.vi.copy;
    copyButton.dataset.textEn = uiText.en.copy;
    copyButton.dataset.ariaLabelVi = uiText.vi.copyAria;
    copyButton.dataset.ariaLabelEn = uiText.en.copyAria;
    copyButton.textContent = uiText[getCurrentLang()].copy;
    copyButton.setAttribute('aria-label', uiText[getCurrentLang()].copyAria);

    pre.parentNode.insertBefore(wrapper, pre);
    wrapper.appendChild(header);
    wrapper.appendChild(pre);
    header.appendChild(dots);
    header.appendChild(language);
    header.appendChild(copyButton);

    copyButton.addEventListener('click', async () => {
      const code = pre.querySelector('code');
      try {
        const copied = await copyText(getLocalizedRawText(code || pre));
        if (!copied) throw new Error('copy command failed');
        copyButton.textContent = uiText[getCurrentLang()].copied;
        copyButton.classList.add('copied');
      } catch (_) {
        copyButton.textContent = uiText[getCurrentLang()].copyFailed;
      }
      window.setTimeout(() => {
        copyButton.textContent = uiText[getCurrentLang()].copy;
        copyButton.classList.remove('copied');
      }, 1800);
    });
  });
}

function setupTabs() {
  document.querySelectorAll('[data-tabs]').forEach((group) => {
    const buttons = [...group.querySelectorAll('[role="tab"][data-tab]')];
    if (!buttons.length) return;

    function activate(button, focus = false) {
      buttons.forEach((item) => {
        const isActive = item === button;
        const panel = group.querySelector(`#${item.dataset.tab}`);
        item.setAttribute('aria-selected', String(isActive));
        item.tabIndex = isActive ? 0 : -1;
        if (panel) panel.hidden = !isActive;
      });
      if (focus) button.focus();
    }

    buttons.forEach((button, index) => {
      const panel = group.querySelector(`#${button.dataset.tab}`);
      button.id = `${button.dataset.tab}-tab`;
      button.setAttribute('aria-controls', button.dataset.tab);
      if (panel) panel.setAttribute('aria-labelledby', button.id);
      button.addEventListener('click', () => activate(button));
      button.addEventListener('keydown', (event) => {
        if (!['ArrowLeft', 'ArrowRight', 'Home', 'End'].includes(event.key)) return;
        event.preventDefault();
        let nextIndex = index;
        if (event.key === 'ArrowRight') nextIndex = (index + 1) % buttons.length;
        if (event.key === 'ArrowLeft') nextIndex = (index - 1 + buttons.length) % buttons.length;
        if (event.key === 'Home') nextIndex = 0;
        if (event.key === 'End') nextIndex = buttons.length - 1;
        activate(buttons[nextIndex], true);
      });
    });

    activate(buttons.find((button) => button.getAttribute('aria-selected') === 'true') || buttons[0]);
  });
}

function uniqueSlug(value, usedIds) {
  const base = normalizeText(value)
    .replace(/[^a-z0-9]+/g, '-')
    .replace(/^-|-$/g, '') || 'section';
  let candidate = base;
  let suffix = 2;
  while (usedIds.has(candidate)) {
    candidate = `${base}-${suffix}`;
    suffix += 1;
  }
  usedIds.add(candidate);
  return candidate;
}

function addHeadingAnchors() {
  const usedIds = new Set([...document.querySelectorAll('[id]')].map((element) => element.id));
  document.querySelectorAll('.doc-section h2, .doc-section h3').forEach((heading) => {
    const section = heading.closest('.doc-section');
    const viHeading = getLocalizedText(heading, 'vi');
    const enHeading = getLocalizedText(heading, 'en');
    if (!heading.id) {
      heading.id = uniqueSlug(`${section ? section.id : 'docs'}-${enHeading || viHeading}`, usedIds);
    }
    const anchor = document.createElement('a');
    anchor.className = 'heading-anchor';
    anchor.href = `#${heading.id}`;
    anchor.textContent = '#';
    anchor.dataset.ariaLabelVi = `${uiText.vi.headingLink} ${viHeading}`;
    anchor.dataset.ariaLabelEn = `${uiText.en.headingLink} ${enHeading}`;
    anchor.setAttribute('aria-label', anchor.getAttribute(`data-aria-label-${getCurrentLang()}`));
    heading.appendChild(anchor);
  });
}

const searchIndex = sections.map((section) => {
  const heading = section.querySelector('h1, h2');
  const paragraph = section.querySelector('.section-heading p, .hero__subtitle, p');
  return { id: section.id, section, heading, paragraph };
});
searchReady = true;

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
  const lang = getCurrentLang();
  const matches = searchIndex
    .map((item) => {
      const title = getLocalizedText(item.heading, lang) || item.id;
      const summary = getLocalizedText(item.paragraph, lang);
      const text = normalizeText(`${item.section.dataset.search || ''} ${getLocalizedText(item.section, lang)}`);
      const titleText = normalizeText(title);
      const exactTitle = titleText.includes(normalized) ? 20 : 0;
      const matchedWords = words.filter((word) => text.includes(word)).length;
      return { ...item, title, summary, text, score: exactTitle + matchedWords };
    })
    .filter((item) => item.score > 0 && words.every((word) => item.text.includes(word)))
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
      if (window.innerWidth <= 820) closeSidebar();
    });
    searchResults.appendChild(link);
  });
  searchResults.hidden = false;
}

searchInput.addEventListener('input', (event) => renderSearch(event.target.value));

searchInput.addEventListener('keydown', (event) => {
  const results = [...searchResults.querySelectorAll('a')];
  if (!results.length) return;
  if (event.key === 'ArrowDown') {
    event.preventDefault();
    selectedSearchIndex = (selectedSearchIndex + 1) % results.length;
  } else if (event.key === 'ArrowUp') {
    event.preventDefault();
    selectedSearchIndex = (selectedSearchIndex - 1 + results.length) % results.length;
  } else if (event.key === 'Enter' && selectedSearchIndex >= 0) {
    event.preventDefault();
    results[selectedSearchIndex].click();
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
    if (window.innerWidth <= 820) openSidebar();
    searchInput.focus();
    searchInput.select();
  }
  if (event.key === 'Escape') {
    clearSearch();
    searchInput.blur();
    closeSidebar();
  }
});

function setActiveSection(sectionId) {
  navLinks.forEach((link) => {
    const active = link.dataset.navSection === sectionId;
    link.classList.toggle('active', active);
    if (active) link.setAttribute('aria-current', 'location');
    else link.removeAttribute('aria-current');
  });
}

const observedSections = navLinks
  .map((link) => document.getElementById(link.dataset.navSection))
  .filter(Boolean);

if ('IntersectionObserver' in window) {
  const visible = new Map();
  const observer = new IntersectionObserver((entries) => {
    entries.forEach((entry) => {
      if (entry.isIntersecting) visible.set(entry.target.id, entry.boundingClientRect.top);
      else visible.delete(entry.target.id);
    });
    if (!visible.size) return;
    const current = [...visible.entries()].sort((a, b) => Math.abs(a[1]) - Math.abs(b[1]))[0][0];
    setActiveSection(current);
  }, {
    rootMargin: '-16% 0px -68% 0px',
    threshold: [0, 0.05, 0.2],
  });
  observedSections.forEach((section) => observer.observe(section));
}

function updateScrollUI() {
  const scrollTop = window.scrollY || document.documentElement.scrollTop;
  const total = document.documentElement.scrollHeight - window.innerHeight;
  const percent = total > 0 ? Math.min(100, Math.max(0, (scrollTop / total) * 100)) : 0;
  readingProgress.style.width = `${percent.toFixed(2)}%`;
  backToTop.classList.toggle('visible', scrollTop > 650);
}

let scrollFrame = 0;
window.addEventListener('scroll', () => {
  if (scrollFrame) return;
  scrollFrame = window.requestAnimationFrame(() => {
    updateScrollUI();
    scrollFrame = 0;
  });
}, { passive: true });

backToTop.addEventListener('click', () => {
  window.scrollTo({ top: 0, behavior: reducedMotion.matches ? 'auto' : 'smooth' });
});

document.getElementById('year').textContent = new Date().getFullYear();
enhanceCodeBlocks();
setupTabs();
addHeadingAnchors();
updateScrollUI();

if (window.location.hash) {
  window.setTimeout(() => {
    const target = document.getElementById(decodeURIComponent(window.location.hash.slice(1)));
    if (target) target.scrollIntoView({ block: 'start' });
  }, 0);
}
async function fetchVersion() {
  try {
    const cached = localStorage.getItem('fbchat_version');
    if (cached) {
      updateVersionDOM(cached);
    }

    const response = await fetch('https://api.github.com/repositories/516174571/releases/latest', {
      headers: { Accept: 'application/vnd.github+json' },
      cache: 'no-store'
    });
    if (!response.ok) return;
    const data = await response.json();
    const tag = data.tag_name;

    if (tag && tag !== cached) {
      localStorage.setItem('fbchat_version', tag);
      updateVersionDOM(tag);
    }
  } catch (_) {
    // Keep the cached or static version when GitHub is unavailable.
  }
}

function updateVersionDOM(tag) {
  let normalizedTag = tag;
  if (normalizedTag.startsWith('v.')) {
    normalizedTag = 'v' + normalizedTag.slice(2);
  }
  const major = normalizedTag.split('.').slice(0, 2).join('.').toUpperCase();
  const bare = normalizedTag.replace(/^v/, '');

  document.querySelectorAll('.version-patch').forEach(el => { el.textContent = normalizedTag; el.classList.remove('skeleton'); });
  document.querySelectorAll('.version-patch-bare').forEach(el => { el.textContent = bare; el.classList.remove('skeleton'); });
  document.querySelectorAll('.version-major').forEach(el => { el.textContent = major; el.classList.remove('skeleton'); });
  document.querySelectorAll('.version-pypi-link').forEach(el => {
    el.href = `https://pypi.org/project/fbchat-v2/${bare}/`;
    el.classList.remove('skeleton');
  });

  const title = document.querySelector('title[data-title-vi][data-title-en]');
  if (title) {
    ['vi', 'en'].forEach((lang) => {
      const attribute = `data-title-${lang}`;
      title.setAttribute(attribute, title.getAttribute(attribute).replace(/v\d+\.\d+\.\d+/, normalizedTag));
    });
  }

  document.querySelectorAll('[data-content-vi][data-content-en]').forEach((element) => {
    ['vi', 'en'].forEach((lang) => {
      const attribute = `data-content-${lang}`;
      const content = element.getAttribute(attribute);
      element.setAttribute(attribute, content.replace(/v\d+\.\d+\.\d+/g, normalizedTag));
    });
  });
  updateLocalizedAttributes(getCurrentLang());
}

void fetchVersion();
dismissPreloader();
