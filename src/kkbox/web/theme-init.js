(function () {
  var THEME_KEY = 'kkbox_ui_theme';
  var SCALE_KEY = 'kkbox_ui_font_scale';
  var VALID_THEMES = { dark: true, light: true };
  var VALID_SCALES = { sm: true, md: true, lg: true };

  function safeGet(key) {
    try {
      return window.localStorage.getItem(key);
    } catch (_err) {
      return null;
    }
  }

  function safeSet(key, val) {
    try {
      window.localStorage.setItem(key, val);
    } catch (_err) {
      // Ignore storage access errors in restricted modes
    }
  }

  function applyTheme(theme) {
    var next = VALID_THEMES[theme] ? theme : 'dark';
    document.documentElement.setAttribute('data-theme', next);
    return next;
  }

  function applyFontScale(scale) {
    var next = VALID_SCALES[scale] ? scale : 'md';
    document.documentElement.setAttribute('data-font-scale', next);
    return next;
  }

  var initialTheme = safeGet(THEME_KEY);
  var initialScale = safeGet(SCALE_KEY);

  applyTheme(VALID_THEMES[initialTheme] ? initialTheme : 'dark');
  applyFontScale(VALID_SCALES[initialScale] ? initialScale : 'md');

  window.__kkboxPrefs = {
    getTheme: function () {
      var attr = document.documentElement.getAttribute('data-theme');
      return VALID_THEMES[attr] ? attr : 'dark';
    },
    setTheme: function (theme) {
      var applied = applyTheme(theme);
      safeSet(THEME_KEY, applied);
      return applied;
    },
    getFontScale: function () {
      var attr = document.documentElement.getAttribute('data-font-scale');
      return VALID_SCALES[attr] ? attr : 'md';
    },
    setFontScale: function (scale) {
      var applied = applyFontScale(scale);
      safeSet(SCALE_KEY, applied);
      return applied;
    },
    THEME_KEY: THEME_KEY,
    SCALE_KEY: SCALE_KEY,
  };

  window.addEventListener('storage', function (event) {
    if (event.key === THEME_KEY && event.newValue) {
      applyTheme(event.newValue);
    }
    if (event.key === SCALE_KEY && event.newValue) {
      applyFontScale(event.newValue);
    }
  });
})();
