/* 통합 화면들이 함께 쓰는 토큰과 API 호출. 토큰은 이 브라우저에만 둔다. */
'use strict';
const studio = (function () {
  const KEY = 'korean-tts-kit-token';
  const given = new URLSearchParams(location.hash.slice(1)).get('token');
  if (given) {
    localStorage.setItem(KEY, given);
    history.replaceState(null, '', location.pathname + location.search);
  }

  async function call(path, options) {
    const o = options || {};
    const headers = Object.assign({ Authorization: 'Bearer ' + (localStorage.getItem(KEY) || '') }, o.headers);
    const response = await fetch(path, { method: o.method || 'GET', headers: headers, body: o.body, cache: 'no-store' });
    if (response.ok) return response;
    const body = await response.json().catch(function () { return {}; });
    const error = new Error((body.error && body.error.message) || '요청이 실패했습니다 (' + response.status + ')');
    error.status = response.status;
    error.issues = (body.error && body.error.issues) || [];
    throw error;
  }

  return {
    setToken: function (value) { localStorage.setItem(KEY, value.trim()); },
    call: call,
    json: async function (path, options) { return (await call(path, options)).json(); }
  };
})();
