# Claude Managed Agents (Amazon Bedrock)

로컬 Web UI + **Claude Managed Agents for Amazon Bedrock** 연동 프로젝트입니다.  
UI는 `agent-skills`의 FastAPI + React 셸을 가져왔고, Agent 루프는 로컬 LangGraph 대신 AWS가 운영하는 Claude Managed Agents에서 실행합니다.

> Preview (2026-12-01 발표). 추가 서비스 요금 없음 — Claude 모델 사용량과 사용한 AWS 리소스만 과금.

## 아키텍처

```text
Browser (React :8501)
    │  REST + SSE (/api/...)
    ▼
FastAPI (application/server.py)   ← 로컬
    │  chat → claude_agent.run_managed_session
    ▼
Claude Managed Agents (Amazon Bedrock)
    │  agent loop / tools / sandbox
    ▼
Customer AWS account (IAM role, optional AgentCore Runtime)
```

| 구분 | 경로 | 역할 |
|------|------|------|
| Web UI | `application/web/`, `application/server.py` | Task·Chat·설정, SSE 스트리밍 |
| Agent | `application/claude_agent.py` | Bedrock Claude Managed Agents 세션 |
| 설치 | `installer.py` / `uninstaller.py` | IAM role + agent/environment + `config.json` |
| Skills / MCP | `application/skills/`, `mcp.list` | `agent-skills`에서 동기화 · Gateway MCP 연결 |

## Claude Managed Agents 요약

Anthropic이 Claude에 맞춰 튜닝한 **매니지드 에이전트 하네스**입니다. 직접 agent loop·sandbox·툴 실행 인프라를 만들지 않아도 됩니다.

### 핵심 개념

| 개념 | 설명 |
|------|------|
| **Agent** | 모델, 시스템 프롬프트, 도구, MCP, skills |
| **Environment** | 실행 위치 (cloud sandbox / self-hosted / AgentCore 등) |
| **Session** | 작업 단위 실행 인스턴스 (상태 유지) |
| **Events** | 사용자 메시지·툴 결과·상태 (SSE) |

내장 도구: Bash, 파일 읽기/쓰기/편집, MCP(AgentCore Gateway).  
Bedrock CMA에서는 Anthropic 호스팅의 `web_search` / `web_fetch` 내장 도구가 **미지원**이라, 웹 검색은 AgentCore Gateway `websearch` MCP로 대체합니다. (상세: [Skills / MCP 사용법](#skills--mcp-사용법))

### AWS에서의 제공 형태

| 경로 | 운영 | 이 프로젝트 |
|------|------|-------------|
| **Claude Managed Agents for Amazon Bedrock** | AWS | **사용** (`AnthropicBedrock`) |
| Claude Platform on AWS | Anthropic (Marketplace) | 미사용 |
| Self-hosted Claude Managed Agents | 고객 | 미사용 (환경 ARN fallback만) |

Bedrock 버전 특징:

- 도구/코드는 **고객 AWS 계정**에서 실행
- IAM으로 agent/session 접근 제어, CloudTrail·CloudWatch
- AgentCore Runtime / Gateway / EventBridge와 연동 가능
- 14개 리전 (예: `us-west-2`, `us-east-1`, `eu-central-1`, `ap-northeast-1/2`, …)
- Beta 헤더 `managed-agents-2026-04-01` (SDK가 자동 설정)

### AgentCore / OpenAI Managed Agents와의 차이

- **AgentCore**: 모델 무관 플랫폼. 이 프로젝트의 *실행 환경*으로 쓸 수 있음.
- **Bedrock Managed Agents for OpenAI**: OpenAI 전용 preview (`/openai/v1/agents/sessions`). Claude 제품과 별개.
- **Messages API / 로컬 LangGraph**: 직접 루프를 짤 때. 장기·다단계 자율 작업에는 Managed Agents가 유리.

참고:

- [AWS What’s New (2026-12-01)](https://aws.amazon.com/about-aws/whats-new/2026/12/claude-managed-agents-amazon-bedrock-preview/)
- [Claude Managed Agents overview](https://platform.claude.com/docs/en/managed-agents/overview)
- [Claude in Amazon Bedrock](https://platform.claude.com/docs/en/build-with-claude/claude-in-amazon-bedrock)

## 빠른 시작

### 1. 의존성

```bash
cd claude-managed-agent
pip install -r requirements.txt
```

AWS 자격 증명과 Bedrock(Claude Managed Agents preview) 접근이 필요합니다. 기본 리전: `us-west-2`.

### 2. 설치 (IAM + Agent/Environment)

```bash
python installer.py
```

수행 내용:

1. `AmazonBedrockClaudeManagedAgentsServiceRole-cmaui` IAM 역할 생성  
   - trust: `bedrock.amazonaws.com` + 로컬 IAM 사용자 AssumeRole  
   - tag: `ManagedAgentsExecutionRole=enabled` (세션 실행에 필수)
2. Anthropic Bedrock SDK로 agent 생성 (모델 ID는 `us.anthropic.claude-sonnet-5` 형식)
3. `application/config.json`에 agent/environment/role ARN 기록

> Bedrock Managed Agents API는 **IAM 사용자 키가 아니라 assumed-role 자격증명**으로만 호출됩니다. installer가 만든 role을 로컬에서 AssumeRole 한 뒤 세션을 엽니다.

### 3. 로컬 UI 실행

```bash
./run_local.sh
# 또는
cd application/web && npm install && npm run build && cd ../..
uvicorn application.server:app --host 0.0.0.0 --port 8501
```

브라우저: [http://localhost:8501](http://localhost:8501)

- localhost에서는 User ID만 입력하면 됩니다 (`local_auth_bypass`).
- 채팅 메시지는 로컬 SQLite에 저장되고, 실제 추론·툴은 Claude Managed Agents 세션에서 실행됩니다.

### 4. CLI 스모크 테스트

```bash
python claude_agent.py "Hello, how can you help me?"
```

### 5. 삭제

```bash
python uninstaller.py --yes
# agent/environment 아카이브까지:
python uninstaller.py --yes --archive
```

## 설정 (`application/config.json`)

| 키 | 설명 |
|----|------|
| `region` | AWS 리전 |
| `claude_managed_agent_id` | Managed Agents agent ID |
| `claude_managed_environment_id` | environment ID 또는 Bedrock project ARN |
| `claude_managed_role_arn` | 세션에 전달하는 IAM role |
| `claude_managed_api_role_arn` | API 서명용 AssumeRole (보통 role과 동일) |
| `local_auth_bypass` | 로컬 User ID 로그인 허용 |
| `claude_managed_system` | agent 시스템 프롬프트 (installer 생성 시) |
| `agentcore_websearch_gateway_arn` | Bedrock CMA에 붙일 websearch Gateway ARN |

SDK로 agent 생성이 실패하면 콘솔에서 agent를 만든 뒤 `claude_managed_agent_id`만 수동으로 넣으면 됩니다. environment는 샘플과 동일한 형태로 fallback됩니다:

`arn:aws:bedrock:{region}:{account}:project/default/anthropic-self-hosted`

## Skills / MCP 사용법

`agent-skills`와 달리 **Task 체크박스 → 로컬 LangGraph 도구**가 아니라, Claude Managed Agents(Bedrock) 규칙에 맞춰 붙입니다.

| | agent-skills | 이 프로젝트 (Bedrock CMA) |
|---|---|---|
| Skill | 로컬 `skills/*/SKILL.md` + LangGraph | 동일 파일을 복사해 두고, **선택 시 프롬프트에 SKILL.md 주입** |
| MCP | 로컬 stdio / HTTP MCP | **AgentCore Gateway만** (`type: aws_agentcore_gateway`) |
| 내장 웹도구 | 모델/툴에 따라 가능 | Bedrock CMA는 `web_fetch` / `web_search` **미지원** (400) |

### Skills

1. `application/skills/` 에 `agent-skills` 스킬 패키지를 복사해 두었습니다 (`skills.list` 포함).
2. UI에서 Skill을 체크하면 해당 `SKILL.md`가 이번 턴 프롬프트에 첨부됩니다.
3. 샌드박스에 파일을 마운트하려면 (선택) S3 mount / AgentCore Runtime V2가 필요합니다.  
   - Agent `skills`: `{type: s3_mount, s3_uri, region, mount_path}`  
   - 또는 `{type: sandbox_path, path: "/mnt/skills"}`

예시 (프롬프트 주입 — 현재 기본 동작):

```text
사용자 질문
---
## Attached skills
### skill:korea-weather
(SKILL.md 내용)
```

### MCP

Bedrock CMA MCP는 **AgentCore Gateway ARN**만 받습니다.

```python
mcp_servers=[{
  "type": "aws_agentcore_gateway",
  "name": "websearch",
  "gateway_arn": "arn:aws:bedrock-agentcore:us-west-2:ACCOUNT:gateway/gateway-websearch-...",
}]
tools=[
  {"type": "agent_toolset_20260401", ...},  # bash/read/write/edit/glob/grep
  {"type": "mcp_toolset", "mcp_server_name": "websearch"},
]
```

- installer가 형제 프로젝트 `agent-skills`에서 **skills 패키지 + skills.list**를 동기화하고, `config.json`의 websearch Gateway ARN을 가져옵니다.
- CMA 실행 역할에 `bedrock-agentcore:InvokeGateway` / `InvokeWebSearch`가 있어야 Gateway MCP가 403 없이 붙습니다 (installer가 정책에 포함).
- UI에서 `websearch`를 체크하면 세션을 `agent_with_overrides`로 열어 해당 Gateway MCP를 켭니다.
- `use-aws`, `memory`, `tavily` 같은 **로컬 stdio MCP**는 Bedrock CMA에 직접 붙일 수 없습니다. Gateway로 올린 뒤 `managed_capabilities.GATEWAY_MCP_MAP` / `config.json`에 ARN을 추가하세요.

### UI에서 쓰는 순서

1. Task 사이드바에서 **Skills** / **MCP** 체크
2. 메시지 전송
3. 서버 로그에 `Skills attached: …`, `MCP selected: …` 가 보이면 반영된 것입니다

관련 코드: `application/managed_capabilities.py`, `application/claude_agent.py`, `application/skills/`, `application/mcp.list`

## 디렉터리

```text
claude-managed-agent/
├── README.md
├── installer.py
├── uninstaller.py
├── claude_agent.py          # CLI 데모
├── requirements.txt
├── run_local.sh
└── application/
    ├── server.py            # FastAPI
    ├── chat.py / runtime_mode.py
    ├── claude_agent.py      # Managed Agents 클라이언트
    ├── managed_capabilities.py  # Skill/MCP 매핑
    ├── skills/              # agent-skills에서 복사
    ├── skills.list / mcp.list
    ├── config.json
    ├── api/                 # session / config / tasks / chat
    └── web/                 # agent-skills React UI
```

## 주의

- Preview/Beta API는 변경될 수 있습니다.
- Managed Agents는 상태형 세션이라 Anthropic 호스팅 경로의 ZDR/HIPAA BAA와는 별도 정책이 적용될 수 있습니다. Bedrock 데이터 처리는 AWS 문서를 따릅니다.
- UI의 RAG/도면/그래프 등은 stub입니다. 채팅 + Managed Agents + Skill 주입 + Gateway MCP가 핵심입니다.
- Skill 스크립트(`skills/*/scripts`)가 샌드박스에 없으면 모델이 로컬 경로를 실행하지 못할 수 있습니다. S3/Runtime 마운트를 추가하면 스크립트까지 실행 가능합니다.

## 실행 결과

아래와 같이 last30days와 같은 Skills을 Claude Managed Agent를 이용할 수 있습니다.

<img width="1261" height="588" alt="image" src="https://github.com/user-attachments/assets/9748efd3-bc1e-4aa0-a673-9d3b250059bd" />
