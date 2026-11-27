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

const integer = new Intl.NumberFormat('vi-VN');
const decimal = new Intl.NumberFormat('vi-VN', { maximumFractionDigits: 3 });
const percent = new Intl.NumberFormat('vi-VN', { style: 'percent', maximumFractionDigits: 1 });
const element = id => document.getElementById(id);
const setText = (id, value) => { element(id).textContent = value; };
const periodLabel = period => period.split('-').reverse().join('/');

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

function drawDistribution(report) {
  const bins = report.distributions[element('feature-choice').value];
  const rows = bins.map(bin => {
    const label = binsLabel(bin);
    const row = node('li', undefined, 'drift-bin');
    row.append(node('span', label, 'drift-bin-label'));
    for (const [key, period] of [['reference', report.reference_period], ['current', report.current_period]]) {
      const share = bin[key + '_share'];
      const group = node('span', undefined, 'drift-meter ' + key);
      const meter = node('meter');
      meter.min = 0;
      meter.max = 1;
      meter.value = share;
      meter.setAttribute('aria-label', [periodLabel(period), label, percent.format(share)].join(' · '));
      group.append(meter, node('span', percent.format(share)));
      row.append(group);
    }
    return row;
  });
  element('distribution-rows').replaceChildren(...rows);
}

function drawReport(report) {
  const reference = periodLabel(report.reference_period);
  const current = periodLabel(report.current_period);
  setText('reference-period', reference);
  setText('current-period', current);
  setText('reference-rows', integer.format(report.reference_rows) + ' snapshot');
  setText('current-rows', integer.format(report.current_rows) + ' snapshot');
  setText('flagged-count', report.flagged_features.length + ' / ' + Object.keys(report.features).length);
  setText('feature-version', report.feature_version);
  setText('chart-reference', reference);
  setText('chart-current', current);
  element('pilot-note').hidden = report.mode !== 'pilot';

  for (const [name, metrics] of Object.entries(report.features)) {
    const row = node('tr');
    row.append(
      node('th', driftLabels[name] || name),
      node('td', metrics.psi === null ? '—' : decimal.format(metrics.psi)),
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
  for (const [index, counts] of evaluation.confusion_matrix.entries()) {
    const row = node('tr');
    row.append(node('th', ['Tiếp tục', 'Rời bỏ'][index]), ...counts.map(count => node('td', integer.format(count))));
    row.firstElementChild.scope = 'row';
    element('confusion-rows').append(row);
  }
  drawDistribution(report);
  element('feature-choice').addEventListener('change', () => drawDistribution(report));
  element('drift-status').hidden = true;
  element('drift-content').hidden = false;
  element('evidently-link').hidden = false;
}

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
