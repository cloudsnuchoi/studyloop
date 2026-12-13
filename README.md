# StudyLoop

시험 범위 파일을 올리고 **“금요일 기말이야. 한 문제씩 공부하자”**라고 시작하세요. 짧은 문답으로 개념을 확인하고, 틀린 내용은 다음 복습 때 다시 꺼냅니다. 한국어 기본, 개인 컴퓨터 한 계정 기준입니다.

## 채팅에서 설치하기

셸을 실행할 수 있는 Claude Code, Gemini CLI, Codex 또는 이 CLI에 연결된 Happy에 아래 문장을 보내세요.

> https://github.com/cloudsnuchoi/studyloop 를 내려받고 AGENTS.md에 따라 전역 설치하고 적용해 줘. doctor로 확인하고 이 대화에서 바로 시험공부를 시작해 줘.

**에이전트는 [설치 및 첫 수업 가이드](AGENTS.md)를 먼저 읽어 주세요.** 새 설정 인식에 호스트 재시작이 필요할 수 있습니다. 이미 공부 중인 방에서 공용 설정을 바꿀 때는 재설치할 필요가 없습니다.

| 환경 | 연결 방식 |
|---|---|
| Gemini CLI | 사용자 BeforeAgent 훅에서 현재 턴에 학습 안내 추가 |
| Claude Code | 사용자 UserPromptSubmit 훅에서 학습 안내 추가 |
| Codex | 사용자 Skill. 자동 선택되지 않으면 `$studyloop`로 시작 |
| Happy | Happy Agent의 기본 Config/AGENTS.md에 학습 전용 지침 등록 (--happy). 매 학습 턴의 CLI 호출은 모델과 권한에 의존. 기존 CLI 기반 Happy는 해당 훅 또는 수동 경로 사용 |
| 일반 웹 채팅 | [대화 수업 규칙](AGENTS.md) 사용 가능. 프로그램 설치나 자동 장기 저장은 지원하지 않음 |

## 직접 설치하기

macOS 또는 Linux에서 Git과 Python 3.9 이상이 필요합니다. 추가 Python 패키지, 별도 API 키, 서버 계정은 필요 없습니다. 사용하는 AI의 계정과 실행 권한은 별도입니다.

```sh
git clone https://github.com/cloudsnuchoi/studyloop.git
cd studyloop
python3 install.py
python3 install.py doctor
~/.local/bin/studyloop profile
```

특정 호스트만 설치하려면 `python3 install.py --claude`처럼 실행합니다. 기본은 감지한 호스트 전체입니다. 업데이트는 저장소에서 `git pull --ff-only` 후 설치와 doctor를 반복합니다. `python3 install.py uninstall`은 학습 DB와 설정 백업을 보존합니다. 설정 파일은 표준 JSON만 지원합니다.

## 첫 10분

- **바로 시작** — “생물학 기말 공부하자. 이 PDF에서 먼저 한 문제만 내 줘.” 자료를 읽는 기능은 사용하는 AI에 달려 있습니다.
- **웹 검사** — 같은 컴퓨터에서 `~/.local/bin/studyloop assess`를 실행합니다. 25단계로 표현 선호, 위치 기억, 규칙 학습, 회상을 확인합니다. 마지막 선택 후 저장하고 채팅에 “완료”를 보내세요. 45분 또는 첫 저장 후 서버가 종료됩니다.
- **원격 Happy** — 휴대폰과 CLI 컴퓨터가 다르면 [검사 HTML 다운로드](https://github.com/cloudsnuchoi/studyloop/releases/latest/download/studyloop.html) 후 JavaScript가 실행되는 브라우저에서 엽니다. JSON 결과를 호스트로 전달하고 “이 결과를 StudyLoop에 가져와 줘”라고 하세요. 직접 실행은 `~/.local/bin/studyloop import studyloop-result.json`입니다. 로컬 HTML 실행이나 첨부가 안 되는 환경에서는 채팅 진단을 사용하세요.
- **설정 변경** — 학습 중 “앞으로 짧게 해줘”, “앞으로 그림으로 해줘”를 보내세요. 다음 학습 턴부터 공용 설정이 적용됩니다. “공부 종료”는 현재 방의 학습 모드를 끕니다.

## 무엇을 기억하나요?

같은 컴퓨터의 같은 사용자 계정에서 공용 선호, 같은 이름의 과목별 개념 기록, 대화방별 다음 단계를 구분합니다. 같은 과목명으로 연결한 새 방은 이전 문제 기록을 공유합니다. 세션 ID가 바뀌면 과목을 다시 알려 주세요. 기기 간 자동 동기화는 없습니다.

웹 검사 결과는 잠정적인 시작 설정입니다. 명시적 설정이 우선합니다. 검사 시간은 참고 기록이며 지능검사나 검증된 심리척도가 아닙니다. 최근 수행에 따라 도움을 조절하고 오답은 10분, 힌트는 1시간, 독립 정답은 하루 뒤부터 복습을 권합니다. 기한 뒤 다시 맞히면 간격을 최대 30일까지 늘립니다. 예약 알림이나 자동 모델 훈련은 없습니다.

훅은 메시지 전 안내를 제공합니다. 실제 채점과 기록은 호스트 AI가 도구를 실행해야 합니다. 호스트가 명령을 실행하지 못하면 진도 저장은 보장되지 않습니다. doctor도 실제 훅 호출까지 보증하지 않습니다.

### 수동 확인 예시

```sh
S=~/.local/bin/studyloop
"$S" start room-a 생물학
"$S" record room-a ATP wrong '산소 없이 ATP가 생기는 경우'
"$S" turn room-b '경제학 공부하자'
"$S" turn room-b '앞으로 그림으로 해줘'
"$S" turn room-a 다음
"$S" status room-a
"$S" prefer format auto
```

## 데이터와 검증

- 로컬 `~/.studyloop/learn.db`에 선호, 진단 답·시간·확신도, 과목, 세션 ID, 개념과 시도 결과, 다음 단계를 평문으로 저장합니다. 프로그램이 전체 채팅이나 파일을 따로 보관하지 않습니다. 학습 요약과 선호는 호스트 AI의 문맥으로 전달됩니다.
- 설정 변경 전 원본을 `~/.studyloop/backups/`에 보존합니다. 백업에 기존 인증 설정이 포함될 수 있습니다. DB, 백업, 검사 링크와 결과 파일은 공개하지 마세요. 삭제하려면 제거 후 보존할 자료를 확인하고 해당 개인 파일을 삭제하세요.
- 개발 검증은 저장소 루트에서 `python3 -m unittest -v`로 실행합니다. 테스트는 임시 홈을 사용합니다.

## 16가지 학습 선호 조합

검사 첫 8문항에서 축마다 두 번씩 응답합니다. S/D는 짧게 또는 자세히, V/T는 도식 또는 글, E/P는 사례 또는 원리 우선, G/I는 안내 또는 독립 시도입니다. 예를 들어 SVEG는 사례 지도형입니다. 실제 학습 효과나 지능을 판정하지 않습니다.

각 축의 앞쪽 선택을 100·75·50·25·0점으로 환산한 산술평균을 반올림해 표시합니다. 건너뛴 답은 제외하고 동점과 무응답은 첫 글자로 임시 표시합니다. 백분위가 아닙니다. 이후 명시한 공용 설정은 검사 결과를 덮어쓰지 않고 수업에 우선 반영됩니다. 이전 검사는 재검사 전까지 유형이 비어 있습니다.

별도 연습용 데이터는 모든 명령의 앞에 같은 프로필명을 지정합니다. 예를 들어 `~/.local/bin/studyloop --learner demo assess`와 `~/.local/bin/studyloop --learner demo profile`입니다. 기본 훅은 기본 사용자를 사용합니다. 이 기능은 로컬 데이터 구분용이며 접근 권한을 분리하지 않습니다.
