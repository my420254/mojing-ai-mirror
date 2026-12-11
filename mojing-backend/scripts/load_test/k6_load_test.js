/**
 * Mojing L2 MVP Step-Load Test & SLO Gate (k6)
 *
 * Usage:
 *   BASE_URL=http://127.0.0.1:8000 TOKEN=<jwt> k6 run scripts/load_test/k6_load_test.js
 */
import http from 'k6/http';
import { check, sleep } from 'k6';
import { Trend, Rate } from 'k6/metrics';

const successLatency = new Trend('success_latency_ms', true);
const bizErrorRate = new Rate('biz_error_rate');

export const options = {
  stages: [
    { duration: '15s', target: 10 },
    { duration: '30s', target: 30 },
    { duration: '30s', target: 60 },
    { duration: '15s', target: 0 },
  ],
  thresholds: {
    http_req_failed: ['rate<0.005'],
    biz_error_rate: ['rate<0.005'],
    success_latency_ms: ['p(95)<500'],
  },
};

const BASE_URL = __ENV.BASE_URL || 'http://127.0.0.1:8000';
const TOKEN = __ENV.TOKEN || '';

const ENDPOINTS = [
  '/gateway/health',
  '/api/mojing/auth/me',
  '/api/mojing/tasks',
  '/api/mojing/chat/sessions',
  '/api/mojing/skincare-cabinet/products',
];

export default function () {
  const headers = {
    'Content-Type': 'application/json',
    ...(TOKEN ? { Authorization: `Bearer ${TOKEN}` } : {}),
  };
  const path = TOKEN
    ? ENDPOINTS[Math.floor(Math.random() * ENDPOINTS.length)]
    : '/gateway/health';

  const res = http.get(`${BASE_URL}${path}`, { headers, timeout: '5s' });
  const okHttp = res.status >= 200 && res.status < 300;
  let okBiz = okHttp;
  if (okHttp && res.headers['Content-Type'] && res.headers['Content-Type'].includes('application/json')) {
    try {
      const body = res.json();
      if (body && typeof body.code === 'number') {
        okBiz = body.code === 0;
      }
    } catch (_) {
      okBiz = false;
    }
  }

  bizErrorRate.add(!okBiz);
  if (okBiz) {
    successLatency.add(res.timings.duration);
  }
  check(res, {
    'HTTP 2xx': () => okHttp,
    'business code === 0': () => okBiz,
  });
  sleep(0.1);
}
