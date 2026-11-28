const $ = id => document.getElementById(id);
const form = $('prediction-form'), manualForm = $('manual-form'), batchForm = $('batch-form');
const errorBox = $('form-error'), statusBox = $('system-status'), statusText = $('system-status-text');
const resultPanel = $('result-panel'), resultState = $('result-state');
const featureOutput = $('feature-output'), batchOutput = $('batch-output');
const riskLabels = {low: 'RỦI RO THẤP', medium: 'RỦI RO TRUNG BÌNH', high: 'RỦI RO CAO'};
const featureNames = Object.keys(FEATURE_META);
const modes = {manual: manualForm, batch: batchForm, lookup: form};
let activeMode = 'lookup', activeController = null;

for (const name of featureNames) {
  const [text, min, max, step, isInt] = FEATURE_META[name];
  const field = document.createElement('div'); field.className = 'field';
  const label = document.createElement('label'); label.htmlFor = 'feature-' + name; label.textContent = text;
  const input = document.createElement('input');
  Object.assign(input, {id: label.htmlFor, type: 'number', min: String(min), max: String(max), step: String(step), placeholder: name});
  input.addEventListener('keydown', e => {
    if (e.ctrlKey || e.metaKey || e.altKey) return;
    if ('eE+'.includes(e.key) || (min >= 0 && e.key === '-') || (isInt && '.,'.includes(e.key))) e.preventDefault();
  });
  field.append(label, input); $('manual-fields').append(field);
}

function resetResultView() {
  $('result-empty').hidden = false; $('result-data').hidden = true;
  featureOutput.hidden = true; batchOutput.hidden = true;
  resultState.textContent = 'ĐANG CHỜ DỮ LIỆU'; resultState.classList.remove('active');
}

document.querySelectorAll('.mode-tabs [role="tab"]').forEach(tab => tab.addEventListener('click', () => {
  if (activeController) { activeController.abort(); activeController = null; }
  activeMode = tab.dataset.mode;
  for (const [m, panel] of Object.entries(modes)) panel.hidden = m !== activeMode;
  document.querySelectorAll('.mode-tabs [role="tab"]').forEach(i => i.setAttribute('aria-selected', String(i === tab)));
  clearError(); resetResultView();
}));

$('api-key').addEventListener('keydown', e => {
  if (e.key === 'Enter') { e.preventDefault(); modes[activeMode].requestSubmit(); }
});

const clearError = () => { errorBox.hidden = true; errorBox.textContent = ''; };
function showError(msg) {
  resetResultView();
  errorBox.textContent = msg; errorBox.hidden = false;
  resultState.textContent = 'CẦN KIỂM TRA INPUT';
}

function readApiKey() {
  const key = $('api-key').value;
  if (!key) { showError('Hãy nhập mã truy cập demo.'); return null; }
  if (!validAsciiKey(key)) { showError('Mã truy cập demo chỉ được chứa ký tự ASCII hợp lệ.'); return null; }
  return key;
}

function renderResult(data) {
  const prob = Number(data.churn_probability);
  if (!Number.isFinite(prob) || prob < 0 || prob > 1 || !Object.hasOwn(riskLabels, data.risk_level) || ![0, 1].includes(data.prediction)) {
    throw new Error('Phản hồi API không đúng định dạng dự đoán.');
  }
  const pct = prob * 100;
  $('result-empty').hidden = true; $('result-data').hidden = false; batchOutput.hidden = true;
  $('score-ring').style.setProperty('--score', pct + '%');
  $('score-value').textContent = pct.toFixed(1) + '%'; $('meter-fill').style.width = pct + '%';
  $('prediction-label').textContent = data.prediction === 1 ? 'Có nguy cơ rời bỏ' : 'Dự đoán tiếp tục';
  const badge = $('risk-badge'); badge.className = 'risk-badge ' + data.risk_level; badge.textContent = riskLabels[data.risk_level];
  $('result-cutoff').textContent = data.as_of_date || 'Kịch bản giả định';
  $('result-model').textContent = String(data.model_version); $('result-feature').textContent = String(data.feature_version);
  $('result-mode').textContent = data.prediction_mode === 'manual_scenario' ? 'Nhập feature' : 'Phát lại lịch sử';
  $('result-disclaimer').textContent = data.prediction_mode === 'manual_scenario'
    ? 'Kịch bản nhập tay có thể thiếu feature và không đại diện cho một khách hàng thật trong dataset.'
    : 'Xác suất của mô hình tại cutoff đã chọn; không phải nhãn churn thật hoặc cam kết khách hàng sẽ rời bỏ.';
  resultState.textContent = 'DỰ ĐOÁN HOÀN TẤT'; resultState.classList.add('active');
  resultPanel.scrollIntoView({behavior: 'smooth', block: 'nearest'});
}

async function postJson(path, body, apiKey, signal, timeoutMs = 30000) {
  const ctrl = new AbortController(), onAbort = () => ctrl.abort();
  signal?.addEventListener('abort', onAbort, {once: true});
  const timer = setTimeout(() => ctrl.abort(), timeoutMs);
  try {
    const res = await fetch(path, {
      method: 'POST', headers: {'content-type': 'application/json', 'x-api-key': apiKey},
      body: JSON.stringify(body), signal: ctrl.signal
    });
    const data = await res.json().catch(() => ({}));
    if (!res.ok) throw new Error(explainHttpError(res, data));
    return data;
  } finally { clearTimeout(timer); signal?.removeEventListener('abort', onAbort); }
}

function addDataTable(target, rows, headings) {
  const table = document.createElement('table'), head = table.createTHead().insertRow();
  headings.forEach(t => { const th = document.createElement('th'); th.textContent = t; head.append(th); });
  const body = table.createTBody();
  rows.forEach(r => { const tr = body.insertRow(); r.forEach(v => { const td = tr.insertCell(); td.textContent = String(v ?? '-'); }); });
  target.replaceChildren(table); target.hidden = false;
}

async function checkHealth() {
  const kicker = $('source-kicker'), desc = $('source-desc');
  try {
    const res = await fetch('/ready', {cache: 'no-store'}), data = await res.json().catch(() => ({}));
    const ready = res.ok && data.status === 'ready';
    statusBox.classList.toggle('ready', ready); statusBox.classList.toggle('degraded', !ready);
    statusText.textContent = ready ? (data.mode === 'pilot' ? 'PILOT' : 'FULL') + ' - MODEL ' + data.model_version : 'MODEL CHƯA SẴN SÀNG';
    kicker.textContent = ready ? (data.mode === 'pilot' ? 'DATASET / PILOT RUN' : 'DATASET / FULL RUN') : 'DATASET / OFFLINE';
    desc.textContent = !ready
      ? 'API đang ở trạng thái chưa sẵn sàng; hãy kiểm tra model và Feature Store trên Azure VM.'
      : data.mode === 'pilot'
        ? 'Đang phục vụ mô hình pilot kiểm tra luồng; không dùng làm kết quả cuối.'
        : 'Đã xử lý đủ 32 file trên Azure VM; kiểm chứng qua ETL audit.';
  } catch {
    statusBox.classList.remove('ready'); statusBox.classList.add('degraded');
    statusText.textContent = 'KHÔNG KẾT NỐI API'; kicker.textContent = 'DATASET / OFFLINE';
    desc.textContent = 'Không thể kết nối tới /ready của API; hãy kiểm tra dịch vụ kkbox-api.';
  }
}

async function runWithButton(btn, loading, idle, task) {
  if (activeController) activeController.abort();
  const ctrl = new AbortController(); activeController = ctrl;
  btn.disabled = true; btn.firstElementChild.textContent = loading;
  resultState.textContent = 'ĐANG TRUY VẤN API'; resultState.classList.remove('active');
  try { await task(ctrl.signal); }
  catch (err) {
    if (activeController === ctrl) {
      showError(err.name === 'AbortError' ? 'API phản hồi quá lâu hoặc đã hủy. Hãy thử lại.' : err.message || 'Không thể kết nối API.');
    }
  } finally {
    btn.disabled = false; btn.firstElementChild.textContent = idle;
    if (activeController === ctrl) activeController = null;
  }
}

form.addEventListener('submit', async e => {
  e.preventDefault(); clearError();
  const subscriber_key = $('subscriber-key').value.trim(), as_of_date = $('as-of-date').value, apiKey = readApiKey();
  if (!apiKey) return;
  if (!validSubscriberKey(subscriber_key)) return showError('Subscriber key phải là chuỗi số thập phân chuẩn trong phạm vi uint64.');
  if (!VALID_CUTOFFS.includes(as_of_date)) return showError('Ngày chốt không được hỗ trợ.');
  await runWithButton($('submit-button'), 'Đang tính toán...', 'Chạy dự đoán', async sig => {
    const payload = {subscriber_key, as_of_date};
    const [feats, pred] = await Promise.all([postJson('/v1/features', payload, apiKey, sig), postJson('/v1/predictions', payload, apiKey, sig)]);
    renderResult(pred);
    addDataTable(featureOutput, Object.entries(feats.features).map(([k, v]) => [FEATURE_META[k]?.[0] || k, v]), ['Feature từ Feast', 'Giá trị']);
    featureOutput.prepend(Object.assign(document.createElement('p'), {textContent: `Đã tra ${featureNames.length} feature - thiếu ${feats.missing_count} giá trị`}));
  });
});

manualForm.addEventListener('submit', async e => {
  e.preventDefault(); clearError(); featureOutput.hidden = true;
  const apiKey = readApiKey(); if (!apiKey) return;
  const features = {};
  for (const name of featureNames) {
    const el = $('feature-' + name), [label, min, max, , isInt] = FEATURE_META[name];
    if (el.validity.badInput) return showError(label + ' chứa giá trị không phải số hợp lệ.');
    const raw = el.value.trim();
    if (raw === '') { features[name] = null; continue; }
    const num = Number(raw);
    if (!Number.isFinite(num) || num < min || num > max) return showError(`${label} phải nằm trong khoảng [${min}, ${max}].`);
    if (isInt && !Number.isInteger(num)) return showError(label + ' phải là số nguyên.');
    features[name] = num;
  }
  if (Object.values(features).every(v => v === null)) return showError('Hãy nhập ít nhất một feature.');
  await runWithButton($('manual-submit'), 'Đang tính toán...', 'Dự đoán kịch bản', async sig => {
    renderResult(await postJson('/v1/predictions/manual', {features}, apiKey, sig));
  });
});

batchForm.addEventListener('submit', async e => {
  e.preventDefault(); clearError(); featureOutput.hidden = true;
  const apiKey = readApiKey(); if (!apiKey) return;
  const file = $('batch-file').files[0];
  if (!file) return showError('Hãy chọn tệp CSV.');
  if (file.size > 256 * 1024) return showError('CSV vượt giới hạn 256 KiB.');
  await runWithButton($('batch-submit'), 'Đang xử lý CSV...', 'Dự đoán hàng loạt', async sig => {
    const data = await postJson('/v1/predictions/batch', {items: parseBatchCsv(await file.text())}, apiKey, sig, 120000);
    $('result-empty').hidden = true; $('result-data').hidden = true;
    addDataTable(batchOutput, data.results.map(i => [i.row, i.subscriber_key, i.as_of_date,
      i.result ? (i.result.churn_probability * 100).toFixed(1) + '%' : '-',
      i.result ? (i.result.prediction === 1 ? 'Rời bỏ' : 'Tiếp tục') : i.error,
      i.result?.model_version || '-']), ['Dòng', 'Subscriber key', 'Ngày chốt', 'Xác suất', 'Kết quả', 'Model']);
    batchOutput.prepend(Object.assign(document.createElement('p'), {textContent: `Tổng ${data.total} - thành công ${data.succeeded} - lỗi ${data.failed}`}));
    resultState.textContent = 'BATCH HOÀN TẤT'; resultState.classList.add('active');
    resultPanel.scrollIntoView({behavior: 'smooth', block: 'nearest'});
  });
});

checkHealth();
