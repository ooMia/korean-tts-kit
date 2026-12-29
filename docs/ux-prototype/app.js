const $ = selector => document.querySelector(selector);
const tabs = [...document.querySelectorAll('[role=tab]')];
function visit(index) {
  tabs.forEach((tab, i) => {
    tab.setAttribute('aria-selected', i === index);
    tab.tabIndex = i === index ? 0 : -1;
    $('#' + tab.getAttribute('aria-controls')).hidden = i !== index;
  });
  document.title = tabs[index].textContent + ' · 한국어 음성 워크벤치';
  window.scrollTo(0, 0);
}
tabs.forEach((tab, i) => {
  tab.onclick = () => visit(i);
  tab.onkeydown = e => {
    const step = {ArrowRight:1, ArrowDown:1, ArrowLeft:-1, ArrowUp:-1}[e.key];
    if (!step) return;
    e.preventDefault();
    const next = (i + step + tabs.length) % tabs.length;
    tabs[next].focus();
    visit(next);
  };
});
visit(1);

// docs/canary-drill.log, steps 3, 6 and 7
const candidate = 'ft-20261229-102536';
const records = [
  ['음색 학습','10:25:35 · 데이터셋 학습','실패','GPU 메모리 부족',
   '음색을 학습할 공간이 부족해 중단됐습니다. 운영 모델 base는 그대로 응답했습니다.',
   '다른 작업의 메모리 사용량을 확인하세요. 같은 데이터셋은 자동으로 재시도하지 않습니다.','학습 조건 비교',2],
  ['모델 등록',candidate,'통과','자동 평가 통과',
   '기준 모델 base와 후보 모두 글자 오류율이 0.0%였습니다.',
   '전체 배포 전에 청취 승인 기록을 확인하세요.','승인 조건 확인',3],
  ['자동 평가','mumbler','탈락','글자 오류율 증가',
   'base보다 27.73%p 높아 허용 범위인 +1.0%p 이내를 벗어났습니다. 청취 세트는 생성되지 않았습니다.',
   '기준 모델과의 차이를 확인하고 후보를 다시 평가하세요.','회귀 지표 비교',3]
];
const panel = $('aside');
let selected;
records.forEach(([name, subject, status, cause, description, advice, action, page], i) => {
  const row = document.createElement('button');
  row.className = 'record';
  row.setAttribute('aria-pressed', false);
  const badge = '<em class="'+(status === '통과' ? '' : 'bad')+'">'+status+'</em>';
  row.innerHTML = '<span>'+name+'<small>'+subject+'</small></span>'+badge;
  row.onclick = () => {
    selected?.setAttribute('aria-pressed', false);
    selected = row;
    row.setAttribute('aria-pressed', true);
    $('#info').innerHTML = '<h2 id="detail">'+name+' '+badge+'</h2>'+subject+
      '<hr><h3>'+cause+'</h3><p>'+description+'</p><h3>다음 할 일</h3><p>'+advice+'</p>';
    $('#next').textContent = action;
    $('#next').onclick = () => {
      if (page === 3) {
        $('#target').selectedIndex = i - 1;
        compare();
      }
      visit(page);
      tabs[page].focus();
    };
    panel.hidden = false;
    panel.scrollTop = 0;
    $('#close').focus({preventScroll:true});
  };
  $('#rows').append(row);
});
$('#close').onclick = () => {
  panel.hidden = true;
  selected.setAttribute('aria-pressed', false);
  selected.focus();
};
document.addEventListener('keydown', e => {
  if (e.key === 'Escape' && !panel.hidden && !$('#history').hidden) $('#close').click();
});

$('textarea').oninput = () => $('pre').textContent = '';
$('#preview').onclick = () => {
  const text = $('textarea').value.trim();
  $('pre').textContent = text ? JSON.stringify({text,engine:'mock',style:'',options:{}}, null, 2) : '읽을 글을 입력하세요.';
};
$('#advanced').onclick = e => {
  $('#fields').hidden = !$('#fields').hidden;
  e.currentTarget.setAttribute('aria-expanded', !$('#fields').hidden);
};
const params = [['배치 크기',1],['음색 학습 횟수',8],['말투 학습 횟수',15]];
function changes() {
  const diff = [];
  document.querySelectorAll('input').forEach((input,i) => {
    const [name,value] = params[i];
    if (!input.validity.valid) diff.push(name+'에 양의 정수를 입력하세요');
    else if (+input.value !== value) diff.push(name+' '+value+' → '+input.value);
  });
  $('#diff').textContent = diff.length ? '사용자 지정 ('+diff.length+') · '+diff.join(', ')+' · 다음 학습에 반영할 초안' : '기본 설정과 같습니다.';
}
params.forEach(([name,value]) => {
  const group = document.createElement('div');
  group.innerHTML = '<label>'+name+' · 기본 '+value+' <input type="number" required min="1" value="'+value+'"></label><button>'+name+' 복원</button>';
  group.querySelector('input').oninput = changes;
  group.querySelector('button').onclick = () => {
    group.querySelector('input').value = value;
    changes();
  };
  $('#fields').append(group);
});
$('#reset').onclick = () => document.querySelectorAll('#fields button').forEach(b => b.click());
changes();

// A local replay of drill steps 8–11. No network or persistence.
let phase = 'waiting';
const target = $('#target'), baseline = $('#baseline');
function compare() {
  const prod = phase === 'live' ? candidate : 'base';
  const options = [prod, 'base', candidate, 'mumbler'];
  baseline.replaceChildren(...[...new Set(options)].map(id => {
    const option = new Option(id + (id === prod ? ' · 운영' : ''), id);
    option.disabled = id === target.value;
    return option;
  }));
  baseline.value = prod === target.value ? 'base' : prod;
  render();
}
function render() {
  const failed = target.value === 'mumbler';
  const waiting = phase === 'waiting';
  const live = phase === 'live';
  $('#metric').textContent = baseline.value !== 'base' ? '이 조합의 평가 결과는 확인 안 함' :
    '글자 오류율 · '+(failed ? '0.0% → 27.73% · 탈락' : '0.0% → 0.0% · 통과');
  $('#traffic').textContent = live ? '운영 · '+candidate : '운영 · base';
  const reason = failed ? '자동 평가 탈락입니다. 후보를 다시 평가하세요.' :
    live ? '이미 운영 중인 모델입니다.' :
    phase === 'back' ? '일부 배포가 종료됐습니다. 훈련을 다시 시작하세요.' :
    baseline.value !== 'base' ? '승인 기준인 base를 선택하세요.' :
    waiting ? '일부 배포 10% · 청취 승인 기록이 필요합니다.' : '일부 배포 10% · 청취 승인 완료';
  $('#reason').textContent = reason;
  $('#deploy').disabled = failed || phase !== 'approved' || baseline.value !== 'base';
  $('#approve').hidden = failed || !waiting || baseline.value !== 'base';
  $('#undo').hidden = failed || phase === 'back';
}
target.onchange = compare;
baseline.onchange = render;
$('#approve').onclick = () => { phase = 'approved'; render(); $('#deploy').focus(); };
$('#again').onclick = () => { phase = 'waiting'; target.selectedIndex = 0; compare(); };
function confirmChange(next, summary) {
  const modal = $('dialog');
  $('dialog p').textContent = summary;
  modal.returnValue = '';
  modal.onclose = () => {
    $("#deploy").classList.add("primary");
    if (modal.returnValue === 'ok') {
      phase = next;
      compare();
      target.focus();
    }
  };
  $("#deploy").classList.remove("primary");
  modal.showModal();
}
$('#deploy').onclick = () => confirmChange('live','base → '+candidate+' · 전체 요청을 전환합니다. 이후 base로 되돌릴 수 있습니다.');
$('#undo').onclick = () => confirmChange('back',candidate+' → base · 후보에 보내는 요청을 중단합니다. 훈련을 다시 시작할 수 있습니다.');
compare();
