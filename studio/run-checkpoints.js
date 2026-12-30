/* 학습 실행이 남긴 중간 체크포인트 API 호출. 화면은 workbench.js 의 ③ 탭이 그린다.
   미리듣기는 GPU 를 쓰고(게이트웨이가 잠시 쉰다), 되감기는 새 staging 모델을 만든다. 둘 다 사람이 누를 때만 부른다. */
'use strict';
const runCheckpoints = (function () {
  function path(run) { return '/api/runs/' + encodeURIComponent(run) + '/checkpoints'; }
  function post(run, pair, action) {
    return studio.json(path(run) + '/' + encodeURIComponent(pair) + '/' + action, { method: 'POST', body: '' });
  }
  return {
    compare: function (run) { return studio.json('/api/runs/' + encodeURIComponent(run) + '/compare', { method: 'POST', body: '' }); },
    comparison: function (run) { return studio.json('/api/runs/' + encodeURIComponent(run) + '/comparison'); },
    list: function (run) { return studio.json(path(run)); },
    preview: function (run, pair) { return post(run, pair, 'preview'); },
    rewind: function (run, pair) { return post(run, pair, 'rewind'); }
  };
})();
