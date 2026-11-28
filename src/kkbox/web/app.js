const form = document.getElementById('prediction-form');
const errorBox = document.getElementById('form-error');
const submitButton = document.getElementById('submit-button');
const statusBox = document.getElementById('system-status');
const statusText = document.getElementById('system-status-text');
const resultPanel = document.getElementById('result-panel');
const resultState = document.getElementById('result-state');
const riskLabels = {low: 'Rủi ro thấp', medium: 'Rủi ro trung bình', high: 'Rủi ro cao'};
const featureNames = Object.keys(FEATURE_META);
const featureLabel = name => FEATURE_META[name]?.[0] || name;
const modes = {manual: document.getElementById('manual-form'), batch: document.getElementById('batch-form'), lookup: form};
const featureOutput = document.getElementById('feature-output');
const batchOutput = document.getElementById('batch-output');
let activeMode = 'lookup';
let activeController = null;

const sidebar = document.querySelector('.sidebar');
const topBar = matchMedia('(max-width: 860px)');
const navSections = Array.from(sidebar.querySelectorAll('.side-nav a[href^="#"]'), link => ({
  link, section: document.getElementById(link.hash.slice(1)),
}));
let navOffset = 0;
let navFrame = 0;
let activeNavLink = sidebar.querySelector('[aria-current="location"]');

function markNavSection({link}) {
  if (activeNavLink === link) return;
  activeNavLink.removeAttribute('aria-current');
  link.setAttribute('aria-current', 'location');
  activeNavLink = link;
}

function syncNavToScroll() {
  navFrame = 0;
  const root = document.documentElement;
  const maxScroll = root.scrollHeight - root.clientHeight;
  const guide = navOffset + 24;
  let visible = navSections[0];
  for (const item of navSections) {
    if (item.section.getBoundingClientRect().top <= guide + 2) visible = item;
  }
  if (maxScroll > 0 && maxScroll - window.scrollY <= 2) {
    // Both short sections can land at the same scroll position near the footer.
    const target = navSections.find(item => item.link.hash === window.location.hash);
    visible = target && target.section.getBoundingClientRect().top >= guide - 2
      ? target : navSections[navSections.length - 1];
  }
  markNavSection(visible);
}

function queueNavSync() {
  if (!navFrame) navFrame = requestAnimationFrame(syncNavToScroll);
}

function updateNavOffset() {
  navOffset = topBar.matches ? sidebar.offsetHeight : 0;
  document.documentElement.style.setProperty('--nav-offset', `${navOffset}px`);
  queueNavSync();
}

function syncNavToHash() {
  const target = navSections.find(item => item.link.hash === window.location.hash);
  if (target) markNavSection(target);
  else queueNavSync();
}

new ResizeObserver(updateNavOffset).observe(sidebar);
topBar.addEventListener('change', updateNavOffset);
window.addEventListener('hashchange', syncNavToHash);
window.addEventListener('scroll', queueNavSync, {passive: true});
updateNavOffset();
syncNavToHash();

for (const name of featureNames) {
  const [text, min, max, step, isInt] = FEATURE_META[name];
  const field = document.createElement('div');
  field.className = 'field';
  const label = document.createElement('label');
  label.htmlFor = 'feature-' + name;
  label.textContent = text;
  const input = document.createElement('input');
  input.id = label.htmlFor;
  input.type = 'number';
  input.min = String(min);
  input.max = String(max);
  input.step = String(step);
  input.placeholder = '—';
  input.title = name;
  input.addEventListener('keydown', event => {
    if (event.ctrlKey || event.metaKey || event.altKey) return;
    if ('eE+'.includes(event.key) || (min >= 0 && event.key === '-') || (isInt && '.,'.includes(event.key))) event.preventDefault();
  });
  field.append(label, input);
  document.getElementById('manual-fields').append(field);
}

// Visual layer: gauge ticks and the panel spotlight. Rests under reduced motion.
const reduceMotion = matchMedia('(prefers-reduced-motion: reduce)').matches;
let gaugeFrame = 0;
document.querySelectorAll('.gauge-ticks').forEach(svg => {
  const ticks = 40;
  for (let i = 0; i <= ticks; i++) {
    const angle = Math.PI * (1 - i / ticks);
    const inner = i % 5 === 0 ? 80 : 86;
    const line = document.createElementNS('http://www.w3.org/2000/svg', 'line');
    line.setAttribute('x1', (120 + inner * Math.cos(angle)).toFixed(2));
    line.setAttribute('y1', (118 - inner * Math.sin(angle)).toFixed(2));
    line.setAttribute('x2', (120 + 100 * Math.cos(angle)).toFixed(2));
    line.setAttribute('y2', (118 - 100 * Math.sin(angle)).toFixed(2));
    line.style.setProperty('--i', i);
    svg.append(line);
  }
});

function animateGauge(percent, risk) {
  const gauge = document.getElementById('score-ring');
  const ticks = gauge.querySelectorAll('line');
  const value = document.getElementById('score-value');
  const final = percent.toFixed(1) + '%';
  const target = percent / 100 * (ticks.length - 1);
  const duration = reduceMotion ? 0 : 900;
  const start = performance.now();
  gauge.dataset.risk = risk;
  cancelAnimationFrame(gaugeFrame);
  const step = now => {
    const t = duration ? Math.min(1, (now - start) / duration) : 1;
    const eased = 1 - Math.pow(1 - t, 3);
    ticks.forEach((tick, i) => tick.classList.toggle('on', percent > 0 && i <= target * eased));
    value.textContent = t < 1 ? (percent * eased).toFixed(1) + '%' : final;
    if (t < 1) gaugeFrame = requestAnimationFrame(step);
  };
  gaugeFrame = requestAnimationFrame(step);
}



document.querySelectorAll('.panel').forEach(panel => panel.addEventListener('pointermove', event => {
  const box = panel.getBoundingClientRect();
  panel.style.setProperty('--mx', event.clientX - box.left + 'px');
  panel.style.setProperty('--my', event.clientY - box.top + 'px');
}));

function resetResultView() {
  document.getElementById('result-data').hidden = featureOutput.hidden = batchOutput.hidden = true;
  document.getElementById('result-empty').hidden = false;
  resultState.textContent = 'Đang chờ dữ liệu';
  resultState.classList.remove('active');
}

document.querySelectorAll('.mode-tabs [role="tab"]').forEach(tab => tab.addEventListener('click', () => {
  if (activeController) { activeController.abort(); activeController = null; }
  activeMode = tab.dataset.mode;
  for (const [mode, panel] of Object.entries(modes)) panel.hidden = mode !== activeMode;
  document.querySelectorAll('.mode-tabs [role="tab"]').forEach(item => item.setAttribute('aria-selected', String(item === tab)));
  clearError();
  resetResultView();
}));

document.getElementById('api-key').addEventListener('keydown', event => {
  if (event.key === 'Enter') {
    event.preventDefault();
    modes[activeMode].requestSubmit();
  }
});

function showError(message) {
  // Never leave the previous customer's result next to a new error.
  resetResultView();
  errorBox.textContent = message;
  errorBox.hidden = false;
  resultState.textContent = 'Cần kiểm tra đầu vào';
}

function clearError() {
  errorBox.hidden = true;
  errorBox.textContent = '';
}

function readApiKey() {
  const key = document.getElementById('api-key').value;
  if (!key) { showError('Hãy nhập mã truy cập demo.'); return null; }
  if (!validAsciiKey(key)) { showError('Mã truy cập chỉ gồm chữ không dấu, số và ký hiệu, không có khoảng trắng.'); return null; }
  return key;
}

function renderResult(data) {
  const probability = Number(data.churn_probability);
  if (!Number.isFinite(probability) || probability < 0 || probability > 1 ||
      !Object.hasOwn(riskLabels, data.risk_level) || ![0, 1].includes(data.prediction)) {
    throw new Error('Phản hồi API không đúng định dạng dự đoán.');
  }
  const percent = probability * 100;
  document.getElementById('result-empty').hidden = true;
  document.getElementById('result-data').hidden = false;
  batchOutput.hidden = true;
  document.getElementById('score-ring').style.setProperty('--score', percent + '%');
  document.getElementById('score-value').textContent = percent.toFixed(1) + '%';
  document.getElementById('meter-fill').style.width = percent + '%';
  animateGauge(percent, data.risk_level);
  const pin = document.getElementById('hero-pin');
  pin.dataset.risk = data.risk_level;
  pin.style.setProperty('--at', percent);
  pin.hidden = false;
  document.getElementById('hero-pin-label').textContent = 'Dự đoán gần nhất: ' + percent.toFixed(1) + '%';
  document.getElementById('prediction-label').textContent = data.prediction === 1 ? 'Có nguy cơ rời bỏ' : 'Dự đoán tiếp tục';
  const badge = document.getElementById('risk-badge');
  badge.className = 'risk-badge ' + data.risk_level;
  badge.textContent = riskLabels[data.risk_level];
  document.getElementById('result-cutoff').textContent = data.as_of_date || 'Kịch bản giả định';
  document.getElementById('result-model').textContent = String(data.model_version);
  document.getElementById('result-feature').textContent = String(data.feature_version);
  document.getElementById('result-mode').textContent = data.prediction_mode === 'manual_scenario' ? 'Nhập feature' : 'Phát lại lịch sử';
  document.getElementById('result-disclaimer').textContent = data.prediction_mode === 'manual_scenario'
    ? 'Kịch bản giả định, không phải khách hàng thật.'
    : 'Xác suất của mô hình, không phải nhãn churn thật.';
  resultState.textContent = 'Đã có kết quả';
  resultState.classList.add('active');
  if (resultPanel) resultPanel.scrollIntoView({behavior: 'smooth', block: 'nearest'});
}

async function postJson(path, body, apiKey, signal, timeoutMs = 30000) {
  // HTTP headers only carry ASCII; fetch() would throw a raw English TypeError otherwise.
  if (!validAsciiKey(apiKey)) throw new Error('Mã truy cập chỉ gồm chữ không dấu, số và ký hiệu, không có khoảng trắng.');
  const controller = new AbortController();
  const onAbort = () => controller.abort();
  if (signal) {
    if (signal.aborted) controller.abort();
    else signal.addEventListener('abort', onAbort, {once: true});
  }
  const timeout = setTimeout(() => controller.abort(), timeoutMs);
  try {
    const response = await fetch(path, {
      method: 'POST', headers: {'content-type': 'application/json', 'x-api-key': apiKey},
      body: JSON.stringify(body), signal: controller.signal
    });
    const data = await response.json().catch(() => ({}));
    if (!response.ok) throw new Error(explainHttpError(response, data));
    return data;
  } finally {
    clearTimeout(timeout);
    if (signal) signal.removeEventListener('abort', onAbort);
  }
}

function addDataTable(target, rows, headings) {
  const table = document.createElement('table');
  const head = table.createTHead().insertRow();
  for (const title of headings) { const cell = document.createElement('th'); cell.textContent = title; head.append(cell); }
  const body = table.createTBody();
  for (const row of rows) {
    const line = body.insertRow();
    for (const value of row) { const cell = line.insertCell(); cell.textContent = String(value ?? '—'); }
  }
  target.replaceChildren(table);
  target.hidden = false;
}

async function checkHealth() {
  try {
    const response = await fetch('/ready', {cache: 'no-store'});
    if (!response.ok) throw new Error('Ready request failed');
    const data = await response.json();
    statusBox.classList.toggle('ready', data.status === 'ready');
    statusBox.classList.toggle('degraded', data.status !== 'ready');
    statusText.textContent = data.status === 'ready'
      ? (data.mode === 'pilot' ? 'Pilot' : 'Full') + ' · ' + data.model_version
      : 'Mô hình chưa sẵn sàng';
  } catch {
    statusBox.classList.remove('ready');
    statusBox.classList.add('degraded');
    statusText.textContent = 'Không kết nối được API';
  }
}

async function runWithButton(btn, loadingText, idleText, task) {
  if (activeController) activeController.abort();
  const ctrl = new AbortController();
  activeController = ctrl;
  btn._ctrl = ctrl;
  btn.disabled = true;
  btn.firstElementChild.textContent = loadingText;
  resultState.textContent = 'Đang gọi API';
  resultState.classList.remove('active');
  try {
    await task(ctrl.signal);
  } catch (error) {
    if (activeController === ctrl) {
      showError(error.name === 'AbortError' ? 'API phản hồi quá lâu hoặc đã hủy. Hãy thử lại.' : error.message || 'Không thể kết nối API.');
    }
  } finally {
    if (btn._ctrl === ctrl) {
      btn.disabled = false;
      btn.firstElementChild.textContent = idleText;
    }
    if (activeController === ctrl) activeController = null;
  }
}

form.addEventListener('submit', async (event) => {
  event.preventDefault();
  clearError();
  const subscriber_key = document.getElementById('subscriber-key').value.trim();
  const as_of_date = document.getElementById('as-of-date').value;
  const apiKey = readApiKey();
  if (!apiKey) return;
  if (!validSubscriberKey(subscriber_key)) return showError('Subscriber key phải là chuỗi số thập phân chuẩn trong phạm vi uint64.');
  if (!VALID_CUTOFFS.includes(as_of_date)) return showError('Ngày chốt không được hỗ trợ.');
  await runWithButton(submitButton, 'Đang tính toán...', 'Chạy dự đoán', async signal => {
    const payload = {subscriber_key, as_of_date};
    const [features, prediction] = await Promise.all([
      postJson('/v1/features', payload, apiKey, signal),
      postJson('/v1/predictions', payload, apiKey, signal)
    ]);
    renderResult(prediction);
    addDataTable(featureOutput, Object.entries(features.features).map(([name, value]) => [featureLabel(name), value]), ['Đặc trưng từ Feast', 'Giá trị']);
    featureOutput.prepend(Object.assign(document.createElement('p'), {textContent: `Đã tra ${featureNames.length} feature · thiếu ${features.missing_count} giá trị`}));
  });
});

document.getElementById('manual-form').addEventListener('submit', async event => {
  event.preventDefault(); clearError(); featureOutput.hidden = true;
  const apiKey = readApiKey();
  if (!apiKey) return;
  const features = {};
  for (const name of featureNames) {
    const input = document.getElementById('feature-' + name);
    const [label, min, max, , isInt] = FEATURE_META[name];
    if (input.validity.badInput) return showError(label + ' chứa giá trị không phải số hợp lệ.');
    const value = input.value.trim();
    if (value === '') { features[name] = null; continue; }
    const num = Number(value);
    if (!Number.isFinite(num) || num < min || num > max) return showError(`${label} phải nằm trong khoảng [${min}, ${max}].`);
    if (isInt && !Number.isInteger(num)) return showError(label + ' phải là số nguyên.');
    features[name] = num;
  }
  if (Object.values(features).every(value => value === null)) return showError('Hãy nhập ít nhất một feature.');
  await runWithButton(document.getElementById('manual-submit'), 'Đang tính toán...', 'Dự đoán kịch bản', async signal => {
    renderResult(await postJson('/v1/predictions/manual', {features}, apiKey, signal));
  });
});

document.getElementById('batch-form').addEventListener('submit', async event => {
  event.preventDefault(); clearError(); featureOutput.hidden = true;
  const apiKey = readApiKey();
  if (!apiKey) return;
  const file = document.getElementById('batch-file').files[0];
  if (!file) return showError('Hãy chọn tệp CSV.');
  if (file.size > 256 * 1024) return showError('CSV vượt giới hạn 256 KiB.');
  await runWithButton(document.getElementById('batch-submit'), 'Đang xử lý CSV...', 'Dự đoán hàng loạt', async signal => {
    const items = parseBatchCsv(await file.text());
    const data = await postJson('/v1/predictions/batch', {items}, apiKey, signal, 120000);
    document.getElementById('result-empty').hidden = true;
    document.getElementById('result-data').hidden = true;
    addDataTable(batchOutput, data.results.map(item => [item.row, item.subscriber_key, item.as_of_date,
      item.result ? (item.result.churn_probability * 100).toFixed(1) + '%' : '—',
      item.result ? (item.result.prediction === 1 ? 'Rời bỏ' : 'Tiếp tục') : item.error,
      item.result?.model_version || '—']), ['Dòng', 'Subscriber key', 'Ngày chốt', 'Xác suất', 'Kết quả', 'Model']);
    batchOutput.prepend(Object.assign(document.createElement('p'), {textContent: `Tổng ${data.total} · thành công ${data.succeeded} · thiếu snapshot ${data.failed}`}));
    resultState.textContent = 'Đã xong lô CSV'; resultState.classList.add('active');
    if (resultPanel) resultPanel.scrollIntoView({behavior: 'smooth', block: 'nearest'});
  });
});

// Hero card: the latest evaluation from the drift artefact. The card keeps its dashes if it is missing.
async function loadModelCard() {
  try {
    const response = await fetch('/demo/drift/data', {cache: 'no-store'});
    if (!response.ok) return;
    const report = await response.json();
    const evaluation = report.evaluation;
    const share = new Intl.NumberFormat('vi-VN', {style: 'percent', maximumFractionDigits: 1});
    const set = (id, value) => { document.getElementById(id).textContent = value; };
    set('hero-recall', share.format(evaluation.recall));
    set('hero-precision', share.format(evaluation.precision));
    set('hero-rows', new Intl.NumberFormat('vi-VN').format(evaluation.test_rows));
    set('hero-drift', report.flagged_features.length + '/' + Object.keys(report.features).length);
    set('hero-scope', 'test ' + evaluation.period.split('-').reverse().join('/'));
    const mark = document.getElementById('hero-threshold-mark');
    mark.style.setProperty('--at', evaluation.threshold * 100);
    mark.hidden = false;
    set('hero-threshold-label', 'Ngưỡng ' + new Intl.NumberFormat('vi-VN').format(evaluation.threshold));
    document.getElementById('hero-threshold-label').style.setProperty('--at', evaluation.threshold * 100);
  } catch { /* the card stays on its placeholders */ }
}

checkHealth();
loadModelCard();
