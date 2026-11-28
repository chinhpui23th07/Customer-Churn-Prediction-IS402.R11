const driftLabels = {
  txn_count_30d: 'Số giao dịch 30 ngày',
  paid_amount_30d: 'Số tiền thanh toán 30 ngày',
  cancel_count_90d: 'Số lần hủy 90 ngày',
  days_since_last_txn: 'Số ngày từ giao dịch gần nhất',
  last_auto_renew: 'Tự gia hạn ở giao dịch gần nhất',
  days_until_expiry: 'Số ngày đến hạn thuê bao',
  active_days_30d: 'Số ngày nghe trong 30 ngày',
  listening_secs_30d: 'Số giây nghe trong 30 ngày',
  days_since_last_listen: 'Số ngày từ lần nghe gần nhất',
  registration_tenure_days: 'Số ngày kể từ lúc đăng ký',
  has_txn_history: 'Có lịch sử giao dịch',
  has_listening_history: 'Có lịch sử nghe',
};

const PSI_FLAG = 0.2;
const integer = new Intl.NumberFormat('vi-VN');
const decimal = new Intl.NumberFormat('vi-VN', { maximumFractionDigits: 3 });
const percent = new Intl.NumberFormat('vi-VN', { style: 'percent', maximumFractionDigits: 1 });
const element = id => document.getElementById(id);
const setText = (id, value) => { element(id).textContent = value; };
const periodLabel = period => period.split('-').reverse().join('/');
const psiLevel = psi => psi === null ? 'none' : psi >= PSI_FLAG ? 'high' : psi >= 0.1 ? 'medium' : 'low';

function node(tag, value, className) {
  const result = document.createElement(tag);
  if (value !== undefined) result.textContent = value;
  if (className) result.className = className;
  return result;
}

function binsLabel({ lower, upper }) {
  if (lower === null) return 'Dưới ' + integer.format(upper);
  if (upper === null) return 'Từ ' + integer.format(lower);
  return integer.format(lower) + ' đến dưới ' + integer.format(upper);
}

// Set custom properties on the next frame so bars grow from their previous size.
function grow(target, property, value) {
  requestAnimationFrame(() => requestAnimationFrame(() => target.style.setProperty(property, value)));
}

function drawDistribution(report) {
  const name = element('feature-choice').value;
  const bins = report.distributions[name];
  const peak = Math.max(...bins.flatMap(bin => [bin.reference_share, bin.current_share]), 0.0001);
  const rows = bins.map(bin => {
    const label = binsLabel(bin);
    const row = node('li', undefined, 'drift-bin');
    const bars = node('div', undefined, 'drift-bars');
    for (const [key, period] of [['reference', report.reference_period], ['current', report.current_period]]) {
      const share = bin[key + '_share'];
      const bar = node('span', undefined, 'drift-bar ' + key);
      bar.setAttribute('role', 'img');
      bar.setAttribute('aria-label', [periodLabel(period), label, percent.format(share)].join(' · '));
      bar.title = periodLabel(period) + ': ' + percent.format(share);
      bar.append(node('b', percent.format(share)));
      bar.style.setProperty('--h', 0);
      bars.append(bar);
      grow(bar, '--h', (share / peak * 100).toFixed(2));
    }
    row.append(bars, node('span', label, 'drift-bin-label'));
    return row;
  });
  element('distribution-rows').replaceChildren(...rows);
  const psi = report.features[name]?.psi ?? null;
  const chip = element('distribution-psi');
  chip.textContent = psi === null ? '' : 'PSI ' + decimal.format(psi);
  chip.dataset.level = psiLevel(psi);
}

function psiCell(psi, scale) {
  const cell = node('td', undefined, 'psi-cell');
  if (psi === null) { cell.textContent = '—'; return cell; }
  const meter = node('span', undefined, 'psi-meter');
  meter.setAttribute('aria-hidden', 'true');
  meter.dataset.level = psiLevel(psi);
  const fill = node('i');
  fill.style.setProperty('--w', 0);
  const mark = node('b');
  mark.style.setProperty('--at', (PSI_FLAG / scale * 100).toFixed(2));
  meter.append(fill, mark);
  cell.append(meter, node('span', decimal.format(psi)));
  grow(fill, '--w', Math.min(100, psi / scale * 100).toFixed(2));
  return cell;
}

function drawReport(report) {
  const reference = periodLabel(report.reference_period);
  const current = periodLabel(report.current_period);
  const featureCount = Object.keys(report.features).length;
  setText('reference-period', reference);
  setText('current-period', current);
  setText('reference-rows', integer.format(report.reference_rows) + ' snapshot');
  setText('current-rows', integer.format(report.current_rows) + ' snapshot');
  setText('flagged-count', report.flagged_features.length + ' / ' + featureCount);
  setText('feature-version', report.feature_version);
  setText('chart-reference', reference);
  setText('chart-current', current);
  element('pilot-note').hidden = report.mode !== 'pilot';

  const verdict = element('drift-verdict');
  const flagged = report.flagged_features.length;
  verdict.textContent = flagged ? flagged + ' đặc trưng cần kiểm tra' : 'Không có đặc trưng vượt ngưỡng';
  verdict.dataset.level = flagged ? 'high' : 'low';
  verdict.hidden = false;

  const psiValues = Object.values(report.features).map(metrics => metrics.psi).filter(psi => psi !== null);
  const scale = Math.max(0.25, ...psiValues) * 1.05;
  for (const [name, metrics] of Object.entries(report.features)) {
    const row = node('tr');
    row.append(
      node('th', driftLabels[name] || name),
      psiCell(metrics.psi, scale),
      node('td', percent.format(metrics.reference_missing_rate)),
      node('td', percent.format(metrics.current_missing_rate)),
      node('td', metrics.drift_flag ? 'Cần kiểm tra' : 'Trong ngưỡng', metrics.drift_flag ? 'drift-flag' : ''),
    );
    row.firstElementChild.scope = 'row';
    element('feature-rows').append(row);
  }

  const evaluation = report.evaluation;
  const model = { xgboost: 'XGBoost', logistic_regression: 'Logistic Regression' }[evaluation.model] || evaluation.model;
  setText('evaluation-scope', [
    model, 'phiên bản ' + evaluation.model_version, 'test ' + periodLabel(evaluation.period),
    integer.format(evaluation.test_rows) + ' snapshot',
  ].join(' · '));
  setText('precision', percent.format(evaluation.precision));
  setText('recall', percent.format(evaluation.recall));
  setText('model-threshold', decimal.format(evaluation.threshold));
  for (const [id, value] of [['precision-bar', evaluation.precision], ['recall-bar', evaluation.recall], ['threshold-bar', evaluation.threshold]]) {
    element(id).style.setProperty('--w', 0);
    grow(element(id), '--w', (value * 100).toFixed(2));
  }
  const peak = Math.max(...evaluation.confusion_matrix.flat(), 1);
  const tags = [['TN', 'FP'], ['FN', 'TP']];
  for (const [index, counts] of evaluation.confusion_matrix.entries()) {
    const row = node('tr');
    row.append(node('th', ['Tiếp tục', 'Rời bỏ'][index]), ...counts.map((count, column) => {
      const cell = node('td', undefined, 'cm-cell ' + (index === column ? 'cm-hit' : 'cm-miss'));
      cell.style.setProperty('--a', (count / peak).toFixed(3));
      cell.append(node('small', tags[index][column]), node('strong', integer.format(count)));
      return cell;
    }));
    row.firstElementChild.scope = 'row';
    element('confusion-rows').append(row);
  }
  drawDistribution(report);
  element('feature-choice').addEventListener('change', () => drawDistribution(report));
  element('drift-status').hidden = true;
  element('drift-content').hidden = false;
  element('evidently-link').hidden = false;
}

document.querySelectorAll('.panel').forEach(panel => panel.addEventListener('pointermove', event => {
  const box = panel.getBoundingClientRect();
  panel.style.setProperty('--mx', event.clientX - box.left + 'px');
  panel.style.setProperty('--my', event.clientY - box.top + 'px');
}));

async function loadReport() {
  try {
    const response = await fetch('/demo/drift/data');
    if (!response.ok) throw new Error('Drift report unavailable');
    drawReport(await response.json());
  } catch {
    setText('drift-status', 'Báo cáo drift chưa có trên máy chủ. Hãy thử lại sau khi pipeline xuất báo cáo.');
  }
}

loadReport();
