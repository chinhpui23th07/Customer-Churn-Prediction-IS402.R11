const MAX_UINT64 = 18446744073709551615n;
const VALID_CUTOFFS = ['2017-01-31', '2017-02-28'];
const FEATURE_META = {
  txn_count_30d: ['Số giao dịch 30 ngày', 0, 1e6, 1, true],
  paid_amount_30d: ['Số tiền thanh toán 30 ngày', 0, 1e9, 'any', false],
  cancel_count_90d: ['Số lần hủy 90 ngày', 0, 1e6, 1, true],
  days_since_last_txn: ['Ngày từ giao dịch cuối', 0, 36500, 1, false],
  last_auto_renew: ['Tự gia hạn gần nhất (0/1)', 0, 1, 1, true],
  days_until_expiry: ['Ngày đến hạn thuê bao', -36500, 36500, 1, false],
  active_days_30d: ['Số ngày nghe 30 ngày', 0, 30, 1, true],
  listening_secs_30d: ['Giây nghe 30 ngày', 0, 2592000, 'any', false],
  days_since_last_listen: ['Ngày từ lần nghe cuối', 0, 36500, 1, false],
  registration_tenure_days: ['Ngày từ khi đăng ký', 0, 36500, 1, false],
  has_txn_history: ['Có lịch sử giao dịch (0/1)', 0, 1, 1, true],
  has_listening_history: ['Có lịch sử nghe (0/1)', 0, 1, 1, true]
};

function validSubscriberKey(value) {
  return /^(0|[1-9][0-9]*)$/.test(value) && value.length <= 20 && BigInt(value) <= MAX_UINT64;
}

function validAsciiKey(value) {
  return Boolean(value) && /^[\x20-\x7E]+$/.test(value);
}

function parseCsvLine(line, delimiter = ',') {
  const cells = [];
  let cur = '', quoted = false, closed = false;
  for (let i = 0; i < line.length; i++) {
    const ch = line[i];
    if (quoted) {
      if (ch === '"' && line[i + 1] === '"') { cur += '"'; i++; }
      else if (ch === '"') { quoted = false; closed = true; }
      else cur += ch;
    } else if (ch === delimiter) { cells.push(cur.trim()); cur = ''; closed = false; }
    else if (ch === '"' && !closed && cur.trim() === '') { quoted = true; cur = ''; }
    else if (closed && /\s/.test(ch)) { continue; }
    else if (ch === '"' || closed) throw new Error('Cú pháp dấu ngoặc kép CSV không hợp lệ.');
    else cur += ch;
  }
  if (quoted) throw new Error('Thiếu dấu ngoặc kép đóng trong tệp CSV.');
  cells.push(cur.trim());
  return cells;
}

function normalizeTwoCols(cells) {
  return cells.length === 3 && cells[2] === '' ? cells.slice(0, 2) : cells;
}

function parseBatchCsv(text) {
  const lines = text.replace(/^\uFEFF/, '').split(/\r?\n/).filter(l => l.trim() !== '');
  if (!lines.length) throw new Error('Tệp CSV rỗng.');
  const headerLine = lines.shift();
  const delimiter = headerLine.includes(';') && !headerLine.includes(',') ? ';' : ',';
  const header = normalizeTwoCols(parseCsvLine(headerLine, delimiter));
  if (header.length !== 2 || header[0] !== 'subscriber_key' || header[1] !== 'as_of_date') {
    throw new Error('CSV phải có đúng hai cột tiêu đề subscriber_key,as_of_date.');
  }
  if (!lines.length || lines.length > 100) {
    throw new Error('CSV cần từ 1 đến 100 dòng dữ liệu.');
  }
  return lines.map((line, idx) => {
    const cells = normalizeTwoCols(parseCsvLine(line, delimiter));
    if (cells.length !== 2 || !validSubscriberKey(cells[0]) || !VALID_CUTOFFS.includes(cells[1])) {
      throw new Error('Dòng ' + (idx + 2) + ' không hợp lệ (cần subscriber_key uint64 và ngày 2017-01-31 hoặc 2017-02-28).');
    }
    return {subscriber_key: cells[0], as_of_date: cells[1]};
  });
}

function explainHttpError(res, data) {
  const map = {
    401: 'Mã truy cập demo chưa đúng. Hãy kiểm tra và thử lại.',
    404: 'Không có snapshot của khách hàng này tại ngày chốt đã chọn.',
    413: 'Dữ liệu gửi lên vượt giới hạn kích thước cho phép.',
    415: 'Định dạng Content-Type không được hỗ trợ (cần application/json).',
    429: 'Quá nhiều yêu cầu trong một phút. Vui lòng thử lại sau.',
    503: 'Model hoặc Feature Store chưa sẵn sàng. Hãy kiểm tra trạng thái hệ thống.'
  };
  if (map[res.status]) return map[res.status];
  if (res.status === 422) {
    return Array.isArray(data.detail) && data.detail[0]?.msg
      ? 'Dữ liệu không hợp lệ: ' + data.detail[0].msg
      : 'Dữ liệu đầu vào không hợp lệ.';
  }
  return typeof data.detail === 'string' ? data.detail : 'API trả về lỗi HTTP ' + res.status + '.';
}

if (typeof module !== 'undefined' && module.exports) {
  module.exports = {
    FEATURE_META, VALID_CUTOFFS, validSubscriberKey, validAsciiKey,
    parseCsvLine, parseBatchCsv, explainHttpError
  };
}
