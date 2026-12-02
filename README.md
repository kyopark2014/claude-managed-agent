# Claude Managed Agents (Amazon Bedrock)

로컬 Web UI + **Claude Managed Agents for Amazon Bedrock** 연동 프로젝트입니다.  
UI는 FastAPI + React 셸을 구성하고, Agent 루프는 로컬 LangGraph 대신 AWS가 운영하는 Claude Managed Agents로 실행합니다.

### 왜 이 구성을 쓰나요?

Anthropic이 Claude에 맞춰 튜닝한 **매니지드 에이전트 하네스**를 AWS Bedrock이 운영하는 서비스로, agent loop·세션·툴 오케스트레이션을 직접 구현·호스팅하지 않아도 긴 자율 작업을 돌릴 수 있습니다. (AgentCore Runtime 호스팅이나 로컬 LangGraph 루프와는 별개입니다.)

긴 다단계 에이전트 작업(코드 작성·실행, 조사, 현대화 등)을 할 때 **루프·재시도·컨텍스트 관리를 직접 짜고 운영하는 비용**이 큽니다. CMA를 쓰면 앱은 UI·권한·Skill/MCP 연결에 집중하고, 실행은 Bedrock에 맡길 수 있습니다.

이 프로젝트를 쓰면 좋은 점:

- **운영 부담 감소** — agent loop를 LangGraph 등으로 직접 유지하지 않아도 됨
- **Claude에 맞춘 실행** — 모델 무관 호스팅이 아니라 Claude용 매니지드 하네스
- **AWS 통제 유지** — IAM·CloudTrail·CloudWatch, 도구는 고객 계정에서 실행
- **빠른 시작 / Preview 요금** — CMA 자체 추가 요금 없이 모델·사용한 AWS 리소스만
- **로컬 UI + 매니지드 백엔드** — 익숙한 `agent-skills` UI로 Skill/MCP를 고르고, 실행만 CMA 세션으로
- **Runtime cold start 회피(기본)** — AgentCore Runtime을 붙이지 않으면 그 특유의 기동 지연이 없음

> Preview (2026-12-01 발표). Claude Managed Agents 추가 서비스 요금 없음 — Claude 모델 사용량과 사용한 AWS 리소스만 과금.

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

### 특징

| 특징 | 설명 |
|------|------|
| **Agent loop 운영 부담 감소** | 계획·툴 호출·재시도·컨텍스트 관리를 AWS/Anthropic이 운영. LangGraph 루프를 직접 유지할 필요가 적음 |
| **Claude에 맞춘 하네스** | Anthropic이 Claude 동작에 맞게 튜닝한 에이전트 런타임 (모델 무관의 AgentCore 호스팅과 역할이 다름) |
| **장기·다단계 작업** | 상태형 Session으로 긴 자율 작업(코드 작성·실행·조사·현대화 등)에 유리 |
| **AWS 계정 안에서 통제** | 도구/코드 실행은 고객 계정, IAM·CloudTrail·CloudWatch로 접근·감사 |
| **추가 서비스 요금 없음 (Preview)** | CMA 자체 요금 없이 Claude 모델 사용량 + 사용한 AWS 리소스만 과금 |
| **AgentCore Runtime cold start 회피** | 루프는 Bedrock CMA에서 동작. Runtime을 environment로 붙이지 않으면 Runtime 특유의 마이크로VM cold start가 없음 |
| **선택적 확장** | 필요할 때만 AgentCore Gateway(MCP)·Runtime(샌드박스)·EventBridge 등을 연결 |
| **로컬 UI + 매니지드 실행** | 이 프로젝트처럼 UI는 로컬에 두고, 에이전트 실행만 CMA에 맡길 수 있음 |

참고로 AgentCore **Code Interpreter**는 별도 제품이고, CMA 기본 경로의 bash/파일 도구로 코드를 실행합니다.

### 핵심 개념

| 개념 | 설명 |
|------|------|
| **Agent** | 모델, 시스템 프롬프트, 도구, MCP, skills |
| **Environment** | 실행 위치 (cloud sandbox / self-hosted / AgentCore 등) |
| **Session** | 작업 단위 실행 인스턴스 (상태 유지) |
| **Events** | 사용자 메시지·툴 결과·상태 (SSE) |

내장 도구: Bash, 파일 읽기/쓰기/편집, MCP(AgentCore Gateway).  
Bedrock CMA에서는 Anthropic 호스팅의 `web_search` / `web_fetch` 내장 도구가 **미지원**이라, 웹 검색은 AgentCore Gateway **`managed-agent`**(내부 `websearch` 타깃)로 대체합니다. (상세: [Skills / MCP / 모델 사용법](#skills--mcp--모델-사용법))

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

### VPC 접근 제한

**부분적으로 가능합니다.** “CMA 서비스 전체를 VPC 안에 가둔다”와 “도구 실행 환경을 VPC로 제한한다”는 다릅니다.

| 대상 | VPC 제한 |
|------|----------|
| Agent 루프·세션·모델 호출 (Bedrock CMA) | 고객 VPC에 넣지 않음. **IAM**으로 접근 제어 |
| bash/파일 도구 샌드박스 | **AgentCore Runtime을 environment로 붙이면** `networkMode: VPC` + subnet/SG로 제한 가능 |
| AgentCore Gateway / Runtime API | VPC 엔드포인트(PrivateLink)로 **사설망에서만** 호출 가능 |

이 프로젝트는 Runtime 없이 `anthropic-self-hosted` environment를 쓰므로, **도구 쪽 VPC 네트워크 제한은 적용되어 있지 않습니다.** 사설 DB·내부 API만 닿게 하려면 AgentCore Runtime을 VPC 모드로 연결해야 합니다.

Runtime VPC 모드 참고:

- 기본값은 인터넷 없음(같은 VPC 리소스만). 외부 출력이 필요하면 private subnet + NAT 등으로 따로 엽니다.
- AgentCore가 ENI를 만들고, security group으로 도달 가능한 대상을 제한합니다.
- 문서: [Configure AgentCore for VPC](https://docs.aws.amazon.com/bedrock-agentcore/latest/devguide/agentcore-vpc.html)

### `anthropic-self-hosted` environment란?

이 프로젝트가 기본으로 쓰는 environment ID입니다.

```text
arn:aws:bedrock:{region}:{account-id}:project/default/anthropic-self-hosted
```

**형식상 AWS(Bedrock) 리소스 ARN**입니다. 다만 EC2·Lambda처럼 직접 만든 인프라가 아니라, **계정에 묶인 Bedrock project 경로**입니다.

| 구분 | 설명 |
|------|------|
| AWS 리소스인가? | **예.** `arn:aws:bedrock:...` → Bedrock 네임스페이스의 계정 스코프 식별자 |
| 내가 프로비저닝한 서버인가? | **아니요.** VPC ENI나 AgentCore Runtime을 띄운 것이 아님 |
| 무엇을 가리키나? | CMA 세션이 “도구를 어디에 돌릴지” 고를 때 쓰는 **environment 참조** (이 프로젝트 기본값) |
| AgentCore Runtime인가? | **아님.** Runtime을 쓰려면 Runtime ARN을 environment로 따로 넣음 |

이름에 `self-hosted`가 있어 Anthropic 문서의 **Self-hosted sandbox**(고객이 worker를 돌림)와 헷갈리기 쉽습니다.  
여기서의 `project/default/anthropic-self-hosted`는 Bedrock CMA preview에서 쓰는 **기본 project/environment ARN 패턴**에 가깝고, “내가 self-hosted worker를 운영 중”이라는 뜻은 아닙니다.

정리:

- **리소스 타입**: 계정 내 Bedrock **project** 식별자 (`claude_managed_environment_id`)
- **루프/세션**: 여전히 Bedrock CMA가 운영
- **도구 샌드박스 VPC 제한**: 이 ARN만으로는 불가 → AgentCore Runtime(VPC 모드) 등을 environment로 연결해야 함

참고:

- [AWS What’s New (2026-12-01)](https://aws.amazon.com/about-aws/whats-new/2026/12/claude-managed-agents-amazon-bedrock-preview/)
- [Claude Managed Agents overview](https://platform.claude.com/docs/en/managed-agents/overview)
- [Claude in Amazon Bedrock](https://platform.claude.com/docs/en/build-with-claude/claude-in-amazon-bedrock)

### AgentCore Runtime으로 바꾸기

기본값은 Runtime 없이 `anthropic-self-hosted` environment입니다. **도구 샌드박스만** AgentCore Runtime으로 바꾸려면 `claude_managed_environment_id`를 Runtime ARN으로 교체하면 됩니다. agent loop·세션·모델 호출은 계속 Bedrock CMA가 담당합니다.

| 항목 | 기본 (`anthropic-self-hosted`) | AgentCore Runtime |
|------|-------------------------------|-------------------|
| `claude_managed_environment_id` | `arn:aws:bedrock:{region}:{account}:project/default/anthropic-self-hosted` | `arn:aws:bedrock-agentcore:{region}:{account}:runtime/...` |
| 도구 실행 위치 | Bedrock project 기본 environment | 세션마다 Runtime 컨테이너(microVM) |
| 운영 대상 | IAM role 정도 | Runtime + ECR 이미지 + Runtime execution role (+ 선택 VPC) |
| cold start | 없음(기본 이점) | 첫 메시지에서 컨테이너 기동 지연 가능 |
| VPC 제한 | 불가 | Runtime `networkMode: VPC`로 가능 |

#### 1. AgentCore Runtime 준비

1. **tool-runner 이미지**가 들어 있는 AgentCore Runtime을 계정에 만듭니다.  
   (CMA는 environments API가 없고, 세션이 Runtime ARN을 `environment_id`로 가리킵니다.)
2. Runtime **execution role**(이미지·로그·스토리지용)과 **session role**(CMA가 assume)을 구분합니다. session role에만 `InvokeAgentRuntime` / `StopRuntimeSession`이 있으면 됩니다.
3. Runtime ARN(또는 endpoint ARN)을 확인합니다.

공식 예제·콘솔·CloudFormation으로 Runtime을 만들 수 있습니다.  
문서: [Claude Managed Agents for Amazon Bedrock](https://docs.aws.amazon.com/bedrock/latest/userguide/claude-managed-agents-bedrock.html) · [Configure AgentCore for VPC](https://docs.aws.amazon.com/bedrock-agentcore/latest/devguide/agentcore-vpc.html)

#### 2. 이 프로젝트에서 전환

`application/config.json`만 수정합니다. 세션 생성 코드는 이미 `environment_id`를 그대로 넘깁니다.

```json
{
  "claude_managed_environment_id": "arn:aws:bedrock-agentcore:us-west-2:ACCOUNT:runtime/YOUR-RUNTIME-ID"
}
```

선택적으로 Runtime ARN을 별도 키에 남겨 둘 수 있습니다 (앱이 필수로 읽지는 않음):

```json
{
  "claude_managed_environment_id": "arn:aws:bedrock-agentcore:us-west-2:ACCOUNT:runtime/YOUR-RUNTIME-ID",
  "agentcore_runtime_arn": "arn:aws:bedrock-agentcore:us-west-2:ACCOUNT:runtime/YOUR-RUNTIME-ID"
}
```

#### 3. IAM 확인

installer가 만든 session role(`AmazonBedrockClaudeManagedAgentsServiceRole-cmaui`)에는 이미 다음이 포함되어 있습니다.

- `bedrock-agentcore:InvokeAgentRuntime`
- `bedrock-agentcore:StopRuntimeSession`
- `bedrock-agentcore:InvokeGateway` (MCP Gateway용)

가능하면 `Resource`를 해당 Runtime ARN / endpoint ARN으로 좁히세요. Runtime execution role은 session role과 **별개**로 유지합니다.

#### 4. 동작 확인

```bash
# UI 재시작 후 새 Task에서 메시지 전송
./run_local.sh

# 또는 CLI
python claude_agent.py "uname -a && pwd"
```

첫 턴에서 Runtime 컨테이너 기동(cold start)이 있을 수 있습니다. 이후 idle timeout(예제 CFN 기본 약 15분) 지나면 다시 기동될 수 있습니다.

#### 5. 되돌리기

```json
{
  "claude_managed_environment_id": "arn:aws:bedrock:us-west-2:ACCOUNT:project/default/anthropic-self-hosted"
}
```

기존 Task/세션은 이전 environment에 묶여 있을 수 있으므로, 전환 후에는 **새 Task**로 확인하는 것이 안전합니다.

#### 언제 Runtime을 쓰나

- 세션마다 **격리된 컨테이너**가 필요할 때
- 사설 DB·내부 API만 닿게 **VPC 네트워크**를 걸 때
- Skills/파일을 **이미지·S3/EFS 마운트**로 샌드박스에 넣고 싶을 때

로컬 개발·빠른 응답·cold start 회피가 목표면 기본 `anthropic-self-hosted`를 유지하세요.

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
2. 기존 agent 확인 후 재사용 — `config.json`의 `claude_managed_agent_id` 또는 동일 이름(`claude-managed-agent`) Active agent가 있으면 **새로 만들지 않음**. 없을 때만 생성 (모델 ID: `us.anthropic.claude-sonnet-5`)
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
| `claude_managed_environment_id` | 기본: `.../project/default/anthropic-self-hosted`. AgentCore Runtime 사용 시 Runtime ARN ([전환 방법](#agentcore-runtime으로-바꾸기)) |
| `claude_managed_role_arn` | 세션에 전달하는 IAM role |
| `claude_managed_api_role_arn` | API 서명용 AssumeRole (보통 role과 동일) |
| `local_auth_bypass` | 로컬 User ID 로그인 허용 |
| `claude_managed_system` | agent 시스템 프롬프트 (installer 생성 시) |
| `agentcore_managed_agent_gateway_arn` | 프로젝트 Gateway (`managed-agent`: use-vault + websearch) ARN |

SDK로 agent 생성이 실패하면 콘솔에서 agent를 만든 뒤 `claude_managed_agent_id`만 수동으로 넣으면 됩니다. environment는 아래 ARN으로 fallback됩니다 (의미는 [`anthropic-self-hosted` environment란?](#anthropic-self-hosted-environment란) 참고):

`arn:aws:bedrock:{region}:{account}:project/default/anthropic-self-hosted`

## Skills / MCP / 모델 사용법

흐름: UI 선택 → `chat.run_agent` → `claude_agent.run_managed_session`.

`agent-skills`와 달리 **Task 체크박스 → 로컬 LangGraph 도구**가 아니라, Claude Managed Agents(Bedrock) 규칙에 맞춰 붙입니다.

| | agent-skills | 이 프로젝트 (Bedrock CMA) |
|---|---|---|
| Skill | 로컬 `skills/*/SKILL.md` + LangGraph | 동일 파일을 복사해 두고, **선택 시 프롬프트에 SKILL.md 주입** |
| MCP | 로컬 stdio / HTTP MCP | **AgentCore Gateway만** (`type: aws_agentcore_gateway`) |
| 내장 웹도구 | 모델/툴에 따라 가능 | Bedrock CMA는 `web_fetch` / `web_search` **미지원** (400) |

진입점:

```python
# application/chat.py
result = claude_agent.run_managed_session(
    text_prompt,
    model_name=model_name,
    skill_list=skill_list or [],
    mcp_servers=mcp_servers or [],
)
```

| 바꾸고 싶은 것 | 고칠 곳 | 런타임 반영 |
|---|---|---|
| 모델 목록/매핑 | `MODEL_MAP` (`claude_agent.py`) | 세션 `agent_with_overrides.model` |
| Skill | `skills/<name>/SKILL.md` + `skills.list` | 프롬프트에 `SKILL.md` 주입 |
| MCP | `GATEWAY_MCP_MAP` + `config.json` ARN + `mcp.list` | 세션 `mcp_servers` + `mcp_toolset` |

### 모델 바꾸기

표시 이름 → Bedrock inference profile ID:

```python
# application/claude_agent.py
MODEL_MAP: dict[str, str] = {
    "Claude 5.5 Opus": "us.anthropic.claude-opus-5-5",
    "Claude 5.5 Sonnet": "us.anthropic.claude-sonnet-5-5",
    "Claude 5.0 Sonnet": "us.anthropic.claude-sonnet-5",
    # ...
}

def resolve_model_id(model_name: str | None) -> str:
    if not model_name:
        return MODEL_MAP[DEFAULT_MODEL_NAME]
    return MODEL_MAP.get(model_name, MODEL_MAP[DEFAULT_MODEL_NAME])
```

세션 생성 시 `agent_with_overrides`로 모델을 덮어씁니다:

```python
# application/claude_agent.py — _session_create_kwargs
overrides = {
    "type": "agent_with_overrides",
    "id": agent_ref,
}
if model_name:
    overrides["model"] = resolve_model_id(model_name)
```

**추가 절차**

1. `MODEL_MAP`에 `"표시이름": "us.anthropic...."` 추가
2. UI 목록은 `application/api/routes_config.py`의 `MODELS = list(MODEL_MAP.keys())`가 자동 반영
3. Task에서 Model 선택 → `run_agent(..., model_name=...)`로 전달

기본값은 `config.json`의 `default_model` / `default_bedrock_model_id`입니다.

### Skill 추가

현재는 샌드박스 마운트 대신 **선택 스킬의 `SKILL.md`를 프롬프트에 주입**합니다.

```python
# application/managed_capabilities.py
def build_skill_prompt_block(skill_names: list[str] | None) -> str:
    ...
    for name in names:
        body = read_skill_markdown(name)  # skills/<name>/SKILL.md
        parts.append(f"\n### skill:{name}\n{body}\n")

# application/claude_agent.py
turn_prompt = managed_capabilities.compose_prompt_with_skills(prompt, skill_list)
```

예시 (프롬프트 주입):

```text
사용자 질문
---
## Attached skills
### skill:korea-weather
(SKILL.md 내용)
```

**추가 절차**

1. `application/skills/<이름>/SKILL.md` 생성 (또는 `agent-skills`에서 복사 — installer가 동기화)
2. `application/skills.list`에 `<이름>` 한 줄 추가 → UI Skill 체크박스에 노출
3. Task에서 체크 → `skill_list=["korea-weather"]`처럼 `run_managed_session`에 전달

### 스크립트형 Skill이 실패할 때 (옵션 A · B)

기본 environment(`anthropic-self-hosted`)에서는 Skill을 **`SKILL.md` 프롬프트 주입만** 합니다.  
`my-vaults`처럼 `$WORKING_DIR/skills/.../scripts/*.py` 실행이 전제인 Skill은 샌드박스에 파일이 없어 **검색 시도 후 세션이 멈추거나** 도구 결과가 비게 됩니다.

| 옵션 | 요약 | 언제 |
|------|------|------|
| **A. use-vault MCP (Gateway)** | vault를 AgentCore Gateway MCP로 붙임. 스크립트 불필요 | **권장 · 현재 적용** |
| **B. Skill 스크립트 마운트** | S3/`sandbox_path`로 `skills/`를 샌드박스에 올림 | 스크립트형 Skill 전반이 필요할 때 |

#### 옵션 A — `managed-agent` Gateway MCP (권장)

1. ob-note `use-vault` AgentCore **Runtime**이 이미 있어야 합니다 (`ob-note/MCP/use-vault`).
2. installer가 프로젝트 IAM Gateway **`managed-agent`**를 만들고(없으면 생성) 타깃을 붙입니다.  
   - `use-vault` → Runtime MCP URL (형제 `ob-note/MCP/use-vault`)  
   - `search-note` → Runtime MCP URL (형제 `ob-note/MCP/search-note`)  
   - `websearch` → AgentCore managed web-search connector
3. `config.json`에 `agentcore_managed_agent_gateway_arn` 등이 기록됩니다.
4. `GATEWAY_MCP_MAP` + `mcp.list`의 **`managed-agent`**로 UI에 노출됩니다. vault·그래프검색·웹검색은 Gateway 내부 타깃으로 포함됩니다.
5. Task에서 **my-vaults** Skill을 고르면 세션에 **managed-agent Gateway가 자동 부착**됩니다 (`augment_mcp_for_skills`).
6. 모델은 `vault_search` / `vault_read` 등을 쓰고, `actor_id=kyopark2014@gmail.com`을 넘깁니다. bash로 `read_vault.py`를 돌리지 않습니다.

```text
Settings «Gateway»: managed-agent
        │
        ▼
CMA session  mcp_servers=[managed-agent]
        │
        ▼
managed-agent Gateway targets
   ├─ use-vault / search-note / websearch
   └─ korea_weather / hr_advisor / last30days
```

재설치·Gateway만 갱신:

```bash
python installer.py   # ensure_managed_agent_gateway 포함
```

삭제 시 Gateway는 **별도 확인**이며 기본값은 **No**입니다.

```bash
python uninstaller.py          # IAM role [y/N], Gateway managed-agent [y/N] (default No)
python uninstaller.py --yes    # 확인 생략 (Gateway 포함 삭제)
```

#### 옵션 B — Skill 패키지를 샌드박스에 마운트

스크립트(`last30days`, `my-vaults` 등)를 bash로 직접 실행하려면 파일이 샌드박스에 있어야 합니다.

1. `application/skills/`를 S3 prefix에 동기화합니다.
2. 에이전트/세션에 skill mount를 넣습니다 (`managed_capabilities.build_agent_skills_from_s3`):

```python
{"type": "s3_mount", "s3_uri": "s3://BUCKET/skills/", "region": "us-west-2", "mount_path": "/mnt/skills"}
# 또는 Runtime 이미지에 심은 경로:
{"type": "sandbox_path", "path": "/mnt/skills"}
```

3. 보통 **AgentCore Runtime V2**를 `claude_managed_environment_id`로 씁니다 ([AgentCore Runtime으로 바꾸기](#agentcore-runtime으로-바꾸기)).
4. Runtime에 `USER_ID`/`VAULT_AGENT_TOKEN`(또는 Secrets Manager 권한)·`WORKING_DIR`를 맞춥니다.

장점: Skill 스크립트 일반 실행. 단점: Runtime cold start·IAM·시크릿 운영 비용.

> vault만 필요하면 **옵션 A**로 충분합니다. 옵션 B는 스크립트 실행이 필수인 Skill용입니다.

### Anthropic 공식 pptx / xlsx / docx / pdf Skill

**Bedrock CMA에는 Anthropic Skills API로 pre-built Skill을 URL·`skill_id`로 등록하는 방법이 없습니다.**  
[Preview limitations](https://docs.aws.amazon.com/bedrock/latest/userguide/claude-managed-agents-bedrock-limitations.html)에 *Skills API (pre-built and custom) — Not available* 로 명시되어 있습니다.  
Claude API의 `container.skills` + `skill_id: pptx|xlsx|docx|pdf` 방식은 Bedrock CMA에서 쓸 수 없습니다.

Anthropic이 공개한 문서 Skill은 오픈소스 폴더입니다: [anthropics/skills](https://github.com/anthropics/skills) (`skills/pptx`, `skills/xlsx`, `skills/docx`, `skills/pdf`).  
이들은 **스크립트형**이라 `SKILL.md` 프롬프트 주입만으로는 동작하지 않고, 실행 환경에 패키지·의존성(`pptxgenjs`, LibreOffice 등)이 있어야 합니다.

| 방법 | 내용 | 비고 |
|------|------|------|
| **폴더 마운트 (옵션 B)** | GitHub에서 `pptx`/`xlsx` 등을 받아 S3 또는 Runtime 이미지/`sandbox_path`에 올림 | CMA에서 공식 Skill을 쓰는 **실질적 방법** |
| **이미지에 포함** | AgentCore Runtime 이미지에 skill + deps 포함 | cold start·이미지 관리 필요 |
| **MCP 대체** | 문서 생성을 AgentCore Runtime MCP 등으로 제공 | Gateway에 별도 타깃 필요 |
| Skills API / URL 등록 | Claude API·claude.ai 전용 | **Bedrock CMA 미지원** |

예시 (옵션 B로 공식 문서 Skill 올리기):

```bash
git clone --depth 1 https://github.com/anthropics/skills /tmp/anthropic-skills
# S3 prefix 예: s3://BUCKET/cma-skills/pptx/ , .../xlsx/
aws s3 sync /tmp/anthropic-skills/skills/pptx s3://BUCKET/cma-skills/pptx/
aws s3 sync /tmp/anthropic-skills/skills/xlsx s3://BUCKET/cma-skills/xlsx/
```

세션/에이전트에 `s3_mount`(또는 Runtime의 `sandbox_path`)를 붙인 뒤, UI `skills.list`에 `pptx` / `xlsx`를 추가하고 Task에서 선택합니다. Runtime에는 해당 Skill이 요구하는 Node/Python/LibreOffice 등이 설치돼 있어야 합니다.

### 사용하지 못하는 script Skill 정리

기본 `anthropic-self-hosted` + 프롬프트 주입만 쓰는 동안:

| 유지 | 삭제 후보 |
|------|-----------|
| knowledge-only (`SKILL.md`만, 스크립트 불필요) | `scripts/`가 있고 **옵션 B 마운트 계획이 없는** Skill |
| Gateway로 대체된 것 (`my-vaults` → **use-vault** MCP) | pptx/xlsx 등 — **마운트 없이** 로컬에만 두면 실행 불가 |

pptx/xlsx를 쓰려면 삭제하지 말고 **위 옵션 B(또는 MCP 대체)** 를 먼저 준비하세요.  
정리 시 `application/skills/<name>/` 삭제 후 `application/skills.list`에서도 해당 줄을 제거합니다.

### MCP 추가

Bedrock CMA MCP는 **AgentCore Gateway ARN**만 받습니다. UI 이름 → config 키 매핑:

```python
# application/managed_capabilities.py — UI는 managed-agent만 (use-vault/websearch는 내부 타깃·레거시 별칭)
GATEWAY_MCP_MAP = {
    "managed-agent": {..., "default_name": "managed-agent"},
}
```

선택 시 Gateway MCP 객체 + `mcp_toolset` 생성 (동일 ARN은 1개로 dedupe):

```python
# resolve_gateway_mcp_servers → 세션 overrides
mcp_servers=[{
  "type": "aws_agentcore_gateway",
  "name": "managed-agent",
  "gateway_arn": "arn:aws:bedrock-agentcore:us-west-2:ACCOUNT:gateway/managed-agent-...",
}]
tools=[
  {"type": "agent_toolset_20260401", ...},  # bash/read/write/edit/glob/grep
  {"type": "mcp_toolset", "mcp_server_name": "managed-agent"},
]
```

**추가 절차** (예: 새 Gateway MCP `weather`)

1. Gateway를 만들고 `config.json`에 ARN 저장  
   `"agentcore_weather_gateway_arn": "arn:aws:bedrock-agentcore:...:gateway/..."`
2. `GATEWAY_MCP_MAP`에 `"weather": {"arn_key": "...", ...}` 추가
3. `application/mcp.list`에 `weather` 추가 (주석 `#` 제거)
4. CMA 실행 role에 `bedrock-agentcore:InvokeGateway` 권한 확인 (installer 정책에 포함)
5. UI에서 체크 → `mcp_servers=["weather"]` → 세션 overrides에 붙음

참고:

- installer가 형제 프로젝트 `agent-skills`에서 **skills 패키지 + skills.list**를 동기화하고, websearch / use-vault Gateway ARN을 `config.json`에 가져오거나 생성합니다.
- `use-aws`, `memory`, `tavily` 같은 **로컬 stdio MCP**는 Bedrock CMA에 직접 붙일 수 없습니다. Gateway로 올린 뒤 위 절차를 따르세요.
- vault/웹검색은 UI에서 **managed-agent** MCP(또는 **my-vaults** Skill — Gateway 자동 부착)를 쓰세요.

### UI에서 쓰는 순서

1. Task 사이드바에서 **Model** / **Skills** / **MCP** 선택  
   - MCP: **managed-agent** (websearch + use-vault 타깃)  
   - vault Skill: **my-vaults**(→ managed-agent Gateway 자동 부착)
2. 메시지 전송
3. 서버 로그에 `Skills attached: …`, `MCP selected: …` 가 보이면 반영된 것입니다

관련 코드: `application/managed_capabilities.py`, `application/claude_agent.py`, `application/chat.py`, `application/api/routes_config.py`, `application/skills/`, `application/mcp.list`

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
- Skill 스크립트(`skills/*/scripts`)가 샌드박스에 없으면 모델이 로컬 경로를 실행하지 못합니다. vault는 [옵션 A](#스크립트형-skill이-실패할-때-옵션-a--b)(`use-vault`), 일반 스크립트는 [옵션 B](#옵션-b--skill-패키지를-샌드박스에-마운트)를 보세요.

## 실행 결과

아래와 같이 last30days와 같은 Skills을 Claude Managed Agent를 이용할 수 있습니다.

<img width="1261" height="588" alt="image" src="https://github.com/user-attachments/assets/9748efd3-bc1e-4aa0-a673-9d3b250059bd" />
