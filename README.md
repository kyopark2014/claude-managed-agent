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
    │  agent loop / tool calls
    ▼
Customer AWS account
  IAM role + tool runner
  (AgentCore Runtime 또는 Self Hosted Tool Runner)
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
Bedrock CMA에서는 Anthropic 호스팅의 `web_search` / `web_fetch` 내장 도구가 **미지원**이라, 웹 검색은 AgentCore Gateway **`agent-gateway`**(내부 `websearch` 타깃)로 대체합니다. (상세: [Skills / MCP / 모델 사용법](#skills--mcp--모델-사용법))

### AWS에서의 제공 형태

| 경로 | 운영 | 이 프로젝트 |
|------|------|-------------|
| **Claude Managed Agents for Amazon Bedrock** | AWS | **사용** (`AnthropicBedrock`) |
| Claude Platform on AWS | Anthropic (Marketplace) | 미사용 |
| Self-hosted Claude Managed Agents | 고객 | 미사용. Bedrock의 self-hosted sandbox는 [Self Hosted Tool Runner](#self-hosted-tool-runner) |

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
| bash/파일 도구 샌드박스 | **AgentCore Runtime을 environment로 붙이면** `networkMode: VPC` + subnet/SG로 제한 가능. self-hosted는 tool runner가 떠 있는 머신/컨테이너의 네트워크를 따름 |
| AgentCore Gateway / Runtime API | VPC 엔드포인트(PrivateLink)로 **사설망에서만** 호출 가능 |

이 프로젝트는 Runtime 없이 `anthropic-self-hosted` environment를 쓰므로, **도구 쪽 VPC 네트워크 제한은 적용되어 있지 않습니다.** 사설 DB·내부 API만 닿게 하려면 AgentCore Runtime을 VPC 모드로 연결하거나, 해당 망에 닿는 머신에서 [Self Hosted Tool Runner](#self-hosted-tool-runner)를 운영해야 합니다.

Runtime VPC 모드 참고:

- 기본값은 인터넷 없음(같은 VPC 리소스만). 외부 출력이 필요하면 private subnet + NAT 등으로 따로 엽니다.
- AgentCore가 ENI를 만들고, security group으로 도달 가능한 대상을 제한합니다.
- 문서: [Configure AgentCore for VPC](https://docs.aws.amazon.com/bedrock-agentcore/latest/devguide/agentcore-vpc.html)

### `anthropic-self-hosted` environment란?

이 프로젝트가 기본으로 쓰는 environment ID입니다.

```text
arn:aws:bedrock:{region}:{account-id}:project/default/anthropic-self-hosted
```

**형식상 AWS(Bedrock) 리소스 ARN**입니다. EC2·Lambda처럼 직접 만든 인프라가 아니라, **계정 Bedrock project의 self-hosted environment ID**입니다. 공식 문서 기준으로 세션의 `environment_id`에 이 값을 넣으면 도구는 **내가 띄운 tool runner**에서 실행됩니다.

| 구분 | 설명 |
|------|------|
| AWS 리소스인가? | **예.** `arn:aws:bedrock:...` → Bedrock 네임스페이스의 계정 스코프 식별자 |
| AgentCore Runtime인가? | **아님.** Runtime을 쓰려면 Runtime ARN을 environment로 따로 넣음 |
| 무엇을 가리키나? | 프로젝트 ARN 뒤에 `/anthropic-self-hosted`를 붙인 **self-hosted sandbox ID** |
| 도구는 어디서 실행되나? | 내가 머신 또는 컨테이너에 띄운 **tool runner**. 세션 1개당 tool runner 1개 |

이 프로젝트의 Web UI는 파일을 첨부한 턴에서 이 ARN으로 세션을 만들고, activation 발급과 tool runner 기동까지 합니다. 첨부 없는 턴과 CLI 데모는 세션만 만듭니다. 수동 운영 절차는 [Self Hosted Tool Runner](#self-hosted-tool-runner), 파일 첨부 흐름은 [CMA에서 파일 첨부하기](#cma에서-파일-첨부하기)를 보세요.

정리:

- **리소스 타입**: 계정 내 Bedrock **project** self-hosted environment (`claude_managed_environment_id`)
- **루프/세션**: 여전히 Bedrock CMA가 운영
- **도구 실행**: self-hosted tool runner, 또는 Runtime ARN으로 바꾼 AgentCore Runtime 샌드박스
- **도구 샌드박스 VPC 제한**: 이 ARN만으로는 AgentCore VPC 모드가 적용되지 않음

참고:

- [AWS What’s New (2026-12-01)](https://aws.amazon.com/about-aws/whats-new/2026/12/claude-managed-agents-amazon-bedrock-preview/)
- [Claude Managed Agents for Amazon Bedrock](https://docs.aws.amazon.com/bedrock/latest/userguide/claude-managed-agents-bedrock.html)
- [Run the tool runner in a self-hosted environment](https://docs.aws.amazon.com/bedrock/latest/userguide/claude-managed-agents-bedrock-self-hosted.html)

### AgentCore Runtime으로 바꾸기

기본값은 Runtime 없이 `anthropic-self-hosted` environment입니다. **도구 샌드박스만** AgentCore Runtime으로 바꾸려면 `claude_managed_environment_id`를 Runtime ARN으로 교체하면 됩니다. agent loop·세션·모델 호출은 계속 Bedrock CMA가 담당합니다.

| 항목 | 기본 (`anthropic-self-hosted`) | AgentCore Runtime |
|------|-------------------------------|-------------------|
| `claude_managed_environment_id` | `arn:aws:bedrock:{region}:{account}:project/default/anthropic-self-hosted` | `arn:aws:bedrock-agentcore:{region}:{account}:runtime/...` |
| 도구 실행 위치 | 내가 띄운 self-hosted tool runner | 세션마다 Runtime 컨테이너(microVM) |
| 운영 대상 | 머신/컨테이너, 연결 롤, 세션별 tool runner | Runtime + ECR 이미지 + Runtime execution role (+ 선택 VPC) |
| 수명 주기 | 내가 시작하고 중지 | 첫 메시지에서 서비스가 컨테이너 시작 |
| VPC 제한 | tool runner 호스트 네트워크 | Runtime `networkMode: VPC`로 가능 |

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

로컬 개발·특정 머신에만 있는 도구/파일이 목표면 [Self Hosted Tool Runner](#self-hosted-tool-runner)를 보세요. 세션별 격리와 호스트 운영 생략이 목표면 AgentCore Runtime을 쓰세요.

## Self Hosted Tool Runner

Self-hosted tool runner는 **Claude Managed Agents for Amazon Bedrock**(프리뷰)의 기능입니다. AgentCore Runtime은 tool runner를 돌리는 환경 두 가지 중 하나입니다. 공식 문서: [Run the tool runner in a self-hosted environment](https://docs.aws.amazon.com/bedrock/latest/userguide/claude-managed-agents-bedrock-self-hosted.html)

### 1. 무엇인가요?

에이전트 루프(모델 호출 및 판단)는 Bedrock 서비스에서 돌아갑니다. `bash`와 파일 도구 호출만 **내가 운영하는 환경**에서 실행됩니다. 이 도구를 실제로 실행하는 프로세스가 **tool runner**입니다.

| | AgentCore Runtime 관리형 샌드박스 | **Self-hosted 샌드박스** |
|---|---|---|
| 실행 위치 | 내 계정의 AgentCore Runtime. 세션마다 컨테이너 1개 | **내가 직접 띄운** 머신 또는 컨테이너 |
| `environment_id` | 런타임 ARN | `프로젝트 ARN/anthropic-self-hosted` |
| 운영 주체 | 런타임, ECR 이미지, 롤 | 머신, 하드닝, 네트워크, 세션별 tool runner |
| 수명 주기 | 첫 메시지에 서비스가 컨테이너를 시작 | 내가 시작하고 중지. **tool runner 1개가 세션 1개를 담당** |
| 쓰는 경우 | 호스트 운영 없이 세션별 격리가 필요할 때 | 도구나 파일이 **특정 머신에만 있을 때**(사내 서버, 로컬 개발 머신 등) |

핵심 특징:

- tool runner가 서비스로 **아웃바운드 연결**만 합니다. 포트를 열지 않으므로 외부에서 접근할 수 없습니다.
- 다른 파일은 내 머신에 남습니다. 서비스로 가는 것은 대화, 도구 호출, 도구 결과(도구가 읽은 파일 내용 포함)입니다.
- **S3 폴더·파일 기능은 AgentCore Runtime에서만** 됩니다. self-hosted 세션이 S3를 지정하면 생성 시 거부됩니다.

```mermaid
sequenceDiagram
    participant App as 내 애플리케이션
    participant Svc as Bedrock (에이전트 루프)
    participant TR as 내 머신의 tool runner
    App->>Svc: POST /sessions (environment_id = .../anthropic-self-hosted)
    App->>Svc: POST /sessions/{id}/bedrock/attachment
    Svc-->>App: activation.json (attachment_token 포함)
    App->>TR: activation.json을 stdin으로 전달해 실행
    TR->>Svc: 아웃바운드 연결 (SigV4, 연결 전용 롤)
    App->>Svc: user.message
    Svc->>TR: bash / 파일 도구 호출
    TR-->>Svc: 실행 결과
    Svc-->>App: 이벤트 스트림
```

이 프로젝트는 기본 `environment_id`로 같은 self-hosted ARN을 씁니다. 파일을 첨부한 턴에서는 앱이 activation을 발급하고 tool runner를 기동합니다. 수동으로 운영하는 절차는 아래와 같습니다. 파일 첨부 흐름은 [CMA에서 파일 첨부하기](#cma에서-파일-첨부하기)를 보세요.

### 2. 사용 방법

#### Step 0. 사전 준비

- 계정 설정의 **session role**과 caller policy. 모델 호출에는 session role을 씁니다. AgentCore Runtime과 ECR 리포지토리는 필요 없습니다.
- **tool runner 번들** `claude-managed-agents-tool-runner.zip`: `cma-tool-runner-linux-arm64`, `cma-tool-runner-linux-x86_64`(glibc 2.28 이상), `cma-tool-runner-macos`.
  - macOS 빌드는 notarize되어 있지 않습니다. `shasum -a 256 bin/cma-tool-runner-macos` 값을 `bin/BUILD-INFO`와 비교한 뒤 `xattr -d com.apple.quarantine bin/cma-tool-runner-macos`를 실행합니다.
- **연결 전용 롤**: CloudFormation에서 `CreateSelfHostedRole=true`로 배포하면 `CmaSelfHostedToolRunnerRole`이 생깁니다. 직접 만들 때는 아래 권한만 줍니다. caller policy는 `bedrock:CreateAnthropicSessionConnection`을 거부하므로, 연결은 tool runner 롤만 합니다.

```json
{
  "Effect": "Allow",
  "Action": "bedrock:CreateAnthropicSessionConnection",
  "Resource": "arn:aws:bedrock:us-west-2:ACCOUNT:project/*/anthropic-session/*"
}
```

`Resource`에 특정 세션만 적으면 그 세션에만 연결되게 제한할 수 있습니다.

```ini
# ~/.aws/config
[profile cma-runner]
role_arn = arn:aws:iam::ACCOUNT:role/CmaSelfHostedToolRunnerRole
source_profile = <평소 쓰는 프로필>
region = us-west-2
```

이 프로젝트 installer가 만든 session role(`AmazonBedrockClaudeManagedAgentsServiceRole-cmaui`)은 모델 호출·Gateway용입니다. tool runner 연결에는 위의 **연결 전용 롤**을 따로 씁니다. attachment 발급에는 caller/session 쪽에 `bedrock:CreateAnthropicSessionAttachment`가 필요합니다.

#### Step 1. 세션 생성과 activation 발급

1. 에이전트를 조회합니다(`GET /agents/{id}`). `resource_arn`에서 마지막 두 세그먼트를 빼면 프로젝트 ARN이 됩니다. 예: `arn:aws:bedrock:us-west-2:ACCOUNT:project/default`
2. 세션을 만듭니다.

   ```text
   POST /sessions
   {
     "agent": "agent_...",
     "environment_id": "arn:aws:bedrock:us-west-2:ACCOUNT:project/default/anthropic-self-hosted"
   }
   ```

3. activation을 받아 `activation.json`으로 저장합니다.

   ```text
   POST /sessions/{session_id}/bedrock/attachment
   { "workspace_directory": "/mnt/workspace" }
   ```

   컨테이너에서는 `workspace_directory`를 `/mnt/workspace`로 맞춥니다. 머신에서 직접 실행할 때는 세션 생성 시 `working_directory`를 그 작업 디렉터리의 절대경로로 지정합니다. 응답의 `attachment_token`(`cmat_...`)은 이 응답에서만 볼 수 있으므로, 모델 명령이 읽을 수 없는 곳에 보관하고 세션이 끝나면 삭제하세요.

#### Step 2. tool runner 실행 (컨테이너 권장)

이미지를 빌드합니다. Apple silicon이나 ARM64 Linux 기준입니다.

```bash
mkdir build && cd build
cp ../LICENSE ../NOTICE ../THIRD-PARTY-NOTICES ../image/Dockerfile .
cp ../bin/cma-tool-runner-linux-arm64 cma-tool-runner
chmod 755 cma-tool-runner
mkdir workspace
docker build --pull -t cma-tool-runner-local .
```

Intel Mac이나 x86-64 Linux에서는 `linux-x86_64` 바이너리를 쓰고 Dockerfile의 `--platform=linux/arm64`를 `linux/amd64`로 바꿉니다.

```bash
mkdir build && cd build
cp ../LICENSE ../NOTICE ../THIRD-PARTY-NOTICES .
cp ../bin/cma-tool-runner-linux-x86_64 cma-tool-runner
chmod 755 cma-tool-runner
mkdir workspace
sed 's|--platform=linux/arm64|--platform=linux/amd64|' ../image/Dockerfile > Dockerfile
docker build --pull -t cma-tool-runner-local .
```

`git`, `python3` 같은 에이전트용 도구는 빌드 전에 Dockerfile에 추가합니다.

이미지 기본 entrypoint는 AgentCore 모드이므로 override해서 `self-hosted` 모드로 시작합니다.

```bash
eval "$(aws configure export-credentials --profile cma-runner --format env)"

docker run -i --rm \
  -e AWS_ACCESS_KEY_ID -e AWS_SECRET_ACCESS_KEY -e AWS_SESSION_TOKEN \
  -e AWS_REGION=us-west-2 \
  --entrypoint /opt/cma/bin/cma-tool-runner \
  cma-tool-runner-local self-hosted < activation.json
```

**첫 메시지를 보내기 전에** 실행해 두세요. 그래야 첫 도구 호출이 왔을 때 이미 연결되어 있습니다. 이후에는 일반 세션처럼 메시지를 보내고 이벤트를 읽으면 됩니다.

#### 머신에서 직접 실행 (테스트용)

```bash
mkdir -p ~/cma-workspace/sesn_...
AWS_PROFILE=cma-runner AWS_REGION=us-west-2 \
  ./bin/cma-tool-runner-macos self-hosted < activation.json
```

Linux에서는 `cma-tool-runner-linux-x86_64` 또는 `cma-tool-runner-linux-arm64`를 씁니다. 세션을 만들 때 `working_directory`를 이 디렉터리의 절대경로로 지정해야 합니다. 이 방식은 경계가 없습니다. 모델이 실행한 명령이 내 사용자가 읽을 수 있는 모든 파일(`~/.aws`, SSH 키 등)을 읽을 수 있으므로 시험용으로만 쓰세요.

#### 종료

`DELETE /sessions/{id}`로 세션을 지우고, tool runner는 Ctrl+C나 컨테이너 중지로 직접 멈춥니다. 세션을 지워도 tool runner는 계속 떠 있습니다.

### 3. 보안상 꼭 지킬 점

tool runner는 모델이 요청한 명령을 **샌드박스 없이 자기 OS 사용자 권한으로** 실행합니다. 원칙은 모델에게 주기 싫은 것은 tool runner에게도 주지 않는 것입니다. tool runner는 명령 환경에서 AWS 자격 증명 변수를 제거하지만, 명령은 그 변수가 가리키던 파일을 읽을 수 있습니다.

- 컨테이너로 실행하고 홈 디렉터리나 `~/.aws`를 **마운트하지 않습니다.** 컨테이너 대신 별도 OS 사용자(전용 홈)를 써도 됩니다.
- 연결 롤에는 `bedrock:CreateAnthropicSessionConnection`만 줍니다. 명령이 그 자격증명을 읽을 수 있기 때문입니다.
- **EC2에서는** 컨테이너가 인스턴스 롤 자격증명을 얻지 못하게 해야 합니다.

  ```bash
  aws ec2 modify-instance-metadata-options --instance-id i-... \
    --http-tokens required --http-put-response-hop-limit 1
  ```

  컨테이너에서 IMDS 토큰이 나오지 않는지 확인합니다.

  ```bash
  docker run --rm --entrypoint bash cma-tool-runner-local -c \
    'exec 3<>/dev/tcp/169.254.169.254/80 && printf "PUT /latest/api/token HTTP/1.1\r\nHost: 169.254.169.254\r\nX-aws-ec2-metadata-token-ttl-seconds: 60\r\n\r\n" >&3 && timeout 3 cat <&3'
  ```

  토큰이 출력되면 컨테이너가 인스턴스 롤에 닿을 수 있습니다.

- 컨테이너의 아웃바운드는 기본적으로 제한이 없습니다. 내부망 접근을 막으려면 서비스 엔드포인트만 허용하는 egress 규칙을 가진 Docker 네트워크를 쓰세요.
- 자격증명은 role session이 끝나면(프로필이 assumed role이면 1시간) 만료됩니다. 세션을 그 안에 끝내거나, attachment를 다시 받아 새 tool runner를 띄우세요.

### 4. 동작 규칙과 트러블슈팅

- **activation 하나당 tool runner 하나**만 띄웁니다. 같은 activation으로 둘을 띄우면 한쪽이 exit 1로 종료되고, 그 사이에 호출이 양쪽에서 실행될 수 있습니다.
- attachment API를 다시 호출하면 새 activation이 발급되고 이전 것은 stale이 됩니다. 이전 tool runner는 종료(exit 1)되므로, 자격증명이 만료됐을 때 교체하는 용도로 쓸 수 있습니다.

| 증상 | 원인 |
|---|---|
| usage만 출력하고 종료 | `self-hosted` 인자를 빼먹음 |
| 읽자마자 종료 | activation 형식 오류 또는 필드 누락 |
| 연결 로그 없음 또는 403 | 롤에 `CreateAnthropicSessionConnection` 권한이 없거나 다른 계정의 자격증명 |
| 403 + credentials expired | 자격증명 만료. 갱신 후 재시작 |
| 404 | 세션 ID나 프로젝트가 틀렸거나 세션이 삭제됨. `attachment_token` 누락 또는 불일치 |
| 409 또는 replaced 후 종료 | stale activation. 새로 발급 |
| 연결 쿼터 대기 로그 | 계정 tool runner 연결이 쿼터보다 빠름. 기다린 뒤 다시 연결 |
| 도구 호출 타임아웃 | 턴 시작 시 tool runner가 미실행 또는 미연결 |

Preview 단계라 API, IAM 액션명, 엔드포인트가 GA 전에 바뀔 수 있습니다.

참고:

- [Run the tool runner in a self-hosted environment](https://docs.aws.amazon.com/bedrock/latest/userguide/claude-managed-agents-bedrock-self-hosted.html)
- [Claude Managed Agents for Amazon Bedrock](https://docs.aws.amazon.com/bedrock/latest/userguide/claude-managed-agents-bedrock.html)
- [Set up permissions and prerequisites](https://docs.aws.amazon.com/bedrock/latest/userguide/claude-managed-agents-bedrock-account-setup.html)
- [AgentCore Runtime으로 바꾸기](#agentcore-runtime으로-바꾸기)

## CMA에서 파일 첨부하기

Bedrock CMA에는 Files API가 없습니다. 이 프로젝트는 self-hosted tool runner를 쓰고, 업로드한 파일을 runner가 볼 수 있는 경로에 둔 뒤 세션의 `sandbox_path`로 알립니다. `sandbox_path`는 파일을 복사하거나 마운트하지 않습니다. 경로가 실제로 있는지도 서비스가 확인하지 않습니다.

### 동작

```text
UI 업로드
  POST /api/files/upload   이미지
  POST /api/files/load     일반 파일
        │
        ▼
application/.workspaces/{user}/uploads/{file}
        │  채팅 files[] 
        ▼
application/.workspaces/{user}/tasks/{task}/uploads/{file}
        │  Docker면 이 폴더를 /mnt/workspace 에 마운트
        ▼
세션 생성
  working_directory = /mnt/workspace
  resources = [{ type: sandbox_path, path: /mnt/workspace/uploads }]
        │
        ▼
POST /sessions/{id}/bedrock/attachment
tool runner 시작 (첫 메시지 전)
        │
        ▼
user.message  — 에이전트가 read/bash로 파일을 읽음
```

1. UI가 이미지면 `/api/files/upload`, 그 외 파일이면 `/api/files/load`로 올립니다.
2. 서버는 파일을 `application/.workspaces/{user}/uploads/`에 저장합니다. Load-files 응답의 `workspace_path`는 `/mnt/workspace/uploads/{file}`입니다.
3. 첨부 파일이 있는 채팅 턴에서 서버는 그 파일을 task 작업 폴더로 복사합니다.
4. self-hosted 세션을 만들 때 `sandbox_path`로 업로드 폴더를 알립니다. 파일마다 resource를 만들지 않고 폴더 하나를 알립니다.
5. activation을 받아 tool runner를 시작한 다음 `user.message`를 보냅니다. 프롬프트에는 runner가 여는 경로를 적습니다.
6. 턴이 끝나면 그 세션의 tool runner를 멈춥니다. 다음 턴은 새 세션을 만들고, 같은 작업 폴더를 다시 연결합니다.

작은 PDF를 메시지 `document` 블록으로 넣는 방식은 쓰지 않습니다. docx, xlsx, csv처럼 문서 블록이 받지 않는 파일도 같은 경로로 처리합니다.

### 사전 준비

- `claude_managed_environment_id`가 `.../project/default/anthropic-self-hosted`여야 합니다. AgentCore Runtime ARN이면 이 파일 첨부 경로는 거절됩니다.
- Docker가 있으면 tool runner를 컨테이너로 띄우고, task 작업 폴더만 `/mnt/workspace`에 마운트합니다. `~/.aws`와 홈 디렉터리는 마운트하지 않습니다.
- Docker가 없으면 호스트에서 tool runner를 실행합니다. 이 경우 모델 명령이 현재 사용자 파일을 읽을 수 있으므로 로컬 개발용입니다. `CMA_TOOL_RUNNER_MODE=docker` 또는 `host`로 고정할 수 있습니다.
- 첫 파일 첨부 때 tool runner 번들을 받습니다. 위치는 `application/tool-runner/`입니다. `CMA_TOOL_RUNNER_BUNDLE`로 다른 경로를 지정할 수 있습니다.
- 연결 전용 롤은 `CmaSelfHostedToolRunnerRole-cmaui`입니다. 권한은 `bedrock:CreateAnthropicSessionConnection`만 있습니다. `python installer.py`가 이 롤을 만들고 `claude_managed_tool_runner_role_arn`에 기록합니다. 롤이 없으면 첫 첨부 때 생성을 시도합니다.
- 세션 attachment 발급은 API 롤로 서명합니다. 이 롤에는 `bedrock:CreateAnthropicSessionAttachment`가 필요합니다. 현재 installer 롤의 `bedrock:*`에 포함됩니다.
- 에이전트 toolset의 `read`가 켜져 있어야 합니다.

번들 수동 다운로드:

```bash
curl -fsSLO https://docs.aws.amazon.com/bedrock/latest/userguide/samples/claude-managed-agents-tool-runner.zip
unzip -q claude-managed-agents-tool-runner.zip
```

### 사용

1. `./run_local.sh`로 UI를 엽니다.
2. 채팅에 이미지나 Load-files로 파일을 첨부합니다.
3. “첨부한 파일을 요약해줘”처럼 보냅니다.
4. 서버 로그에 `Staged … attachment`, `Tool runner started`, `Agent session`이 보이면 연결된 것입니다.
5. 에이전트 이벤트에 `read` 또는 `bash`가 나오고, 대상이 `/mnt/workspace/uploads/…`이면 파일을 읽은 것입니다.

업로드 파일은 최대 50 MiB입니다. 채팅 메시지에 파일 내용을 직접 넣지 않으므로 요청 본문 2 MiB 제한과는 별개입니다.

### 관련 코드

| 경로 | 역할 |
|------|------|
| `application/api/routes_files.py` | 업로드, Load-files, 첨부 파일 보기 |
| `application/workspace.py` | 사용자 업로드 저장, task 작업 폴더로 복사 |
| `application/tool_runner.py` | 번들/이미지 준비, 연결 롤, attachment, runner 시작·종료 |
| `application/claude_agent.py` | `sandbox_path` 세션 생성 후 tool runner 연결 |
| `application/chat.py` | 채팅 `files`를 managed session으로 전달 |

도구 실행 위치와 수동 runner 절차는 [Self Hosted Tool Runner](#self-hosted-tool-runner)를 보세요.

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
| `claude_managed_environment_id` | 기본: `.../project/default/anthropic-self-hosted` ([Self Hosted Tool Runner](#self-hosted-tool-runner)). AgentCore Runtime 사용 시 Runtime ARN ([전환 방법](#agentcore-runtime으로-바꾸기)) |
| `claude_managed_role_arn` | 세션에 전달하는 IAM role |
| `claude_managed_api_role_arn` | API 서명용 AssumeRole (보통 role과 동일) |
| `local_auth_bypass` | 로컬 User ID 로그인 허용 |
| `claude_managed_system` | agent 시스템 프롬프트 (installer 생성 시) |
| `agentcore_managed_agent_gateway_arn` | 프로젝트 Gateway (`agent-gateway`: use-vault + websearch) ARN |

SDK로 agent 생성이 실패하면 콘솔에서 agent를 만든 뒤 `claude_managed_agent_id`만 수동으로 넣으면 됩니다. environment는 아래 ARN으로 fallback됩니다 (의미는 [`anthropic-self-hosted` environment란?](#anthropic-self-hosted-environment란) · [Self Hosted Tool Runner](#self-hosted-tool-runner) 참고):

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
`$WORKING_DIR/skills/.../scripts/*.py` 실행이 전제인 Skill은 샌드박스에 파일이 없어 **검색 시도 후 세션이 멈추거나** 도구 결과가 비게 됩니다.

| 옵션 | 요약 | 언제 |
|------|------|------|
| **A. use-vault MCP (Gateway)** | vault를 AgentCore Gateway MCP로 붙임. 스크립트 불필요 | **권장 · 현재 적용** |
| **B. Skill 스크립트 마운트** | S3/`sandbox_path`로 `skills/`를 샌드박스에 올림 | 스크립트형 Skill 전반이 필요할 때 |

#### 옵션 A — `agent-gateway` Gateway MCP (권장)

1. ob-note `use-vault` AgentCore **Runtime**이 이미 있어야 합니다 (`ob-note/MCP/use-vault`).
2. installer가 프로젝트 IAM Gateway **`agent-gateway`**를 만들고(없으면 생성) 타깃을 붙입니다. MCP `supportedVersions`는 `2025-03-26`, `2025-06-18`, `2025-11-25`, `2026-07-28`입니다.
   - `use-vault` → Runtime MCP URL (형제 `ob-note/MCP/use-vault`)  
   - `search-note` → Runtime MCP URL (형제 `ob-note/MCP/search-note`)  
   - `websearch` → AgentCore managed web-search connector
3. `config.json`에 `agentcore_managed_agent_gateway_arn` 등이 기록됩니다.
4. `GATEWAY_MCP_MAP` + `mcp.list`의 **`agent-gateway`**로 UI에 노출됩니다. vault·그래프검색·웹검색은 Gateway 내부 타깃으로 포함됩니다.
5. vault 작업은 Settings에서 **agent-gateway** Gateway를 선택한 뒤 `vault_search` / `vault_read` 등을 쓰고, `actor_id=kyopark2014@gmail.com`을 넘깁니다.

```text
Settings «Gateway»: agent-gateway
        │
        ▼
CMA session  mcp_servers=[agent-gateway]
        │
        ▼
agent-gateway Gateway targets
   ├─ use-vault / search-note / websearch
   └─ korea_weather / hr_advisor / last30days
```

재설치·Gateway만 갱신:

```bash
python installer.py   # ensure_managed_agent_gateway 포함
```

삭제 시 Gateway는 **별도 확인**이며 기본값은 **No**입니다.

```bash
python uninstaller.py          # IAM role [y/N], Gateway agent-gateway [y/N] (default No)
python uninstaller.py --yes    # 확인 생략 (Gateway 포함 삭제)
```

#### 옵션 B — Skill 패키지를 샌드박스에 마운트

스크립트(`last30days` 등)를 bash로 직접 실행하려면 파일이 샌드박스에 있어야 합니다.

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
| vault는 **agent-gateway** Gateway(use-vault 타깃) | pptx/xlsx 등 — **마운트 없이** 로컬에만 두면 실행 불가 |

pptx/xlsx를 쓰려면 삭제하지 말고 **위 옵션 B(또는 MCP 대체)** 를 먼저 준비하세요.  
정리 시 `application/skills/<name>/` 삭제 후 `application/skills.list`에서도 해당 줄을 제거합니다.

### MCP 추가

Bedrock CMA MCP는 **AgentCore Gateway ARN**만 받습니다. UI 이름 → config 키 매핑:

```python
# application/managed_capabilities.py — UI는 agent-gateway만 (use-vault/websearch는 내부 타깃·레거시 별칭)
GATEWAY_MCP_MAP = {
    "agent-gateway": {..., "default_name": "agent-gateway"},
}
```

선택 시 Gateway MCP 객체 + `mcp_toolset` 생성 (동일 ARN은 1개로 dedupe):

```python
# resolve_gateway_mcp_servers → 세션 overrides
mcp_servers=[{
  "type": "aws_agentcore_gateway",
  "name": "agent-gateway",
  "gateway_arn": "arn:aws:bedrock-agentcore:us-west-2:ACCOUNT:gateway/agent-gateway-...",
}]
tools=[
  {"type": "agent_toolset_20260401", ...},  # bash/read/write/edit/glob/grep
  {"type": "mcp_toolset", "mcp_server_name": "agent-gateway"},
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
- vault/웹검색은 Settings **Gateway**에서 **agent-gateway**를 선택하세요.

### UI에서 쓰는 순서

1. Task 사이드바에서 **Model** / **Skills** / **Gateway** 선택  
   - Gateway: **agent-gateway** (use-vault / search-note / websearch / … 타깃)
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
    ├── workspace.py         # 업로드 파일과 task 작업 폴더
    ├── tool_runner.py       # self-hosted tool runner
    ├── skills/              # Script 없는 skill들
    ├── skills.list / mcp.list
    ├── config.json
    ├── api/                 # session / config / tasks / chat / files
    └── web/                 # agent-skills React UI
```

## 주의

- Preview/Beta API는 변경될 수 있습니다.
- Managed Agents는 상태형 세션이라 Anthropic 호스팅 경로의 ZDR/HIPAA BAA와는 별도 정책이 적용될 수 있습니다. Bedrock 데이터 처리는 AWS 문서를 따릅니다.
- UI의 RAG/도면/그래프 등은 stub입니다. 채팅 + Managed Agents + Skill 주입 + Gateway MCP + self-hosted 파일 첨부가 핵심입니다.
- Skill 스크립트(`skills/*/scripts`)가 샌드박스에 없으면 모델이 로컬 경로를 실행하지 못합니다. vault는 [옵션 A](#스크립트형-skill이-실패할-때-옵션-a--b)(`use-vault`), 일반 스크립트는 [옵션 B](#옵션-b--skill-패키지를-샌드박스에-마운트)를 보세요.

## 실행 결과

아래와 같이 last30days와 같은 Skills을 Claude Managed Agent를 이용할 수 있습니다.

<img width="1261" height="588" alt="image" src="https://github.com/user-attachments/assets/9748efd3-bc1e-4aa0-a673-9d3b250059bd" />

그림을 넣고 아래와 같이 질문을 하면 그림 내용을 파악하여 설명을 제공할 수 있습니다.

<img width="756" height="409" alt="image" src="https://github.com/user-attachments/assets/6a3e970c-a514-4ed6-8d70-feb65138d22f" />

아래와 같이 문서를 첨부하고 질문을 하면 문서를 읽고 답변을 할 수 있습니다.

<img width="765" height="418" alt="image" src="https://github.com/user-attachments/assets/0b9a6789-e933-41bb-9671-53bd1c2717a9" />
