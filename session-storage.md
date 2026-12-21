# Claude Managed Agents 파일 첨부와 session storage

AWS 문서 기준으로 **Claude Managed Agents for Amazon Bedrock**에 파일을 넣고, 세션 동안 그 파일을 유지하는 방법을 정리합니다.

조사일: 2026-12-21. 대상은 Preview API입니다. API와 IAM 액션 이름은 GA 전에 바뀔 수 있습니다.

## 한 줄 요약

Bedrock CMA에는 Anthropic **Files API가 없습니다.** 파일을 `file_id`로 붙일 수 없고, 공식 경로는 아래 세 가지입니다.

1. **메시지에 직접 넣기** — 작은 PDF/텍스트/이미지를 `user.message`의 `document`/`image` 블록으로 보냅니다. 대화 컨텍스트에만 들어가고, 샌드박스 파일은 아닙니다.
2. **샌드박스에 파일 두기** — S3 `s3_object`/`s3_mount`, 이미지/`sandbox_path`, S3 Files/EFS. 에이전트가 `read`/`bash`로 읽습니다.
3. **session storage** — AgentCore Runtime 설정입니다. 파일을 *넣는* API가 아니라, 컨테이너가 교체돼도 `/mnt/workspace` 같은 작업 폴더를 **같은 세션 안에서** 유지합니다.

현재 이 프로젝트는 `anthropic-self-hosted` environment를 쓰므로, `s3_object`/`s3_mount`와 AgentCore session storage는 아직 해당되지 않습니다.

## 문서에서 구분해야 할 세 가지

| 개념 | 무엇인가 | 파일을 넣나 | 유지 범위 |
|------|----------|-------------|-----------|
| Files API / `file_id` | Anthropic Managed Agents의 파일 업로드 | Bedrock CMA에서는 불가 | — |
| 세션 `resources` (`s3_object`, `s3_mount`, `sandbox_path`) | 세션 생성 시 샌드박스에 파일/폴더를 알리거나 복사·마운트 | 넣음 | 세션 생성 시에만 지정. 컨테이너 재시작 시 S3 쪽은 다시 마운트/복사 |
| AgentCore **session storage** | Runtime의 `filesystemConfigurations.sessionStorage` | 넣지 않음. 이미 있는 작업 폴더를 유지 | 같은 CMA 세션의 컨테이너 교체 사이. 세션 삭제·Runtime 버전 업데이트·14일 idle이면 사라짐 |

`POST /sessions/{id}/bedrock/attachment`는 파일 첨부가 아닙니다. self-hosted tool runner를 세션에 연결하는 API입니다.

콘솔 세션 화면에도 파일 업로드 UI는 없습니다. 초기 메시지, 환경, 스킬, 메모리, Runtime의 Filesystem(Session storage / EFS / S3 Files)만 있습니다.

## Files API가 없는 이유와 거절되는 요청

[Preview limitations](https://docs.aws.amazon.com/bedrock/latest/userguide/claude-managed-agents-bedrock-limitations.html)와 [REST API reference](https://docs.aws.amazon.com/bedrock/latest/userguide/claude-managed-agents-bedrock-api-reference.html)에 다음이 명시되어 있습니다.

- Files, skills, vaults, deployments API 경로는 `404`입니다. 메시지 예: `"the files API is not available on Amazon Bedrock"`.
- `document` 블록이 `file_id`나 URL을 가리키면 거절됩니다. 이미지도 URL/`file_id`를 받지 않습니다.
- 세션 리소스 `file`, `github_repository`는 거절됩니다.
- `/sessions/{id}/resources`는 `404`입니다.
- 세션 `resources`는 **생성 시에만** 지정할 수 있고, 나중에 추가·변경할 수 없습니다.

AWS가 Files API 대신 안내하는 방법:

- S3 파일을 `s3_object`로 세션에 복사
- S3 폴더를 `s3_mount`로 마운트
- Amazon S3 Files로 버킷을 Runtime에 마운트 (`s3-files` 예제)
- 파일을 tool runner 이미지에 포함

## 방법 1. 메시지에 문서/이미지를 직접 넣기

`POST /sessions/{id}/events`의 `user.message` `content`에 `text`, `image`, `document`를 넣을 수 있습니다. 세션 생성 시 `initial_events`로도 보낼 수 있습니다. `initial_events`는 최대 50개입니다.

| 블록 | Bedrock에서 허용되는 소스 |
|------|---------------------------|
| `document` | base64 PDF (`application/pdf`) 또는 평문 (`type: text`, `media_type: text/plain`) |
| `image` | base64만. 예: `image/png`, `image/jpeg`, `image/gif`, `image/webp` |

요청 본문은 **최대 2 MiB**(2,097,152 bytes)입니다. 이미 base64로 커진 문서/이미지가 이 한도에 걸리고, 초과하면 `413`입니다. `.docx`, `.xlsx` 같은 바이너리는 이 document 블록의 대상이 아닙니다.

```json
{
  "events": [{
    "type": "user.message",
    "content": [
      { "type": "text", "text": "이 PDF를 요약하세요." },
      {
        "type": "document",
        "source": {
          "type": "base64",
          "media_type": "application/pdf",
          "data": "<base64>"
        },
        "title": "report"
      }
    ]
  }]
}
```

이 방식은 에이전트 **대화 컨텍스트**에 문서를 넣습니다. 샌드박스 파일시스템에 저장하지 않으므로, 에이전트가 나중에 `read`로 다시 열 수는 없습니다. session storage와도 무관합니다.

근거:

- [Work with sessions, events, and results](https://docs.aws.amazon.com/bedrock/latest/userguide/claude-managed-agents-bedrock-sessions.html)
- [Events (Amazon Bedrock)](https://platform.claude.com/docs/en/api/beta/bedrock/sessions/events)

## 방법 2. S3 파일을 세션에 복사 (`s3_object`)

Files API 대체로 AWS가 명시한 방법입니다. 세션을 만들 때 `resources`에 `s3_object`를 넣으면, tool runner가 객체를 컨테이너 경로로 **한 번 복사**합니다. 복사본 변경은 S3로 돌아가지 않습니다. 서비스 자체는 버킷을 읽지 않고, tool runner가 tool runner role로 S3에 접근합니다.

```json
POST /sessions
{
  "agent": "agent_...",
  "environment_id": "arn:aws:bedrock-agentcore:us-west-2:111122223333:runtime/cma_tool_runner-...",
  "resources": [
    {
      "type": "s3_object",
      "s3_uri": "s3://amzn-s3-demo-bucket/reference/rates-2026.csv",
      "region": "us-west-2",
      "mount_path": "/mnt/workspace/inputs/rates-2026.csv",
      "description": "This year's rate table"
    }
  ]
}
```

| 필드 | 의미 |
|------|------|
| `s3_uri` | `s3://bucket/key`. 객체는 `/`로 끝나면 안 됨 |
| `region` | 버킷 Region |
| `mount_path` | 복사될 **파일 전체 경로**. `/mnt/workspace` 자체는 불가, 그 아래는 가능 |
| `description`, `instructions` | 모델이 읽는 설명. 각각 최대 1,024 / 4,096자 |

제약:

- **AgentCore Runtime V2**가 필요합니다. self-hosted 세션은 `s3_object`/`s3_mount`를 생성 시 거절합니다.
- S3 마운트용 tool runner 이미지가 필요합니다. 기본 `image/Dockerfile`로는 폴더를 마운트할 수 없습니다. 번들의 `Dockerfile.s3-mounts` 또는 `cma-env.py --s3-mounts`를 씁니다.
- 객체당 100 MB, 세션 객체 합계 250 MB, 준비 시간 60초. 1 MB = 1,000,000 bytes.
- `sandbox_path` + `s3_mount` + `s3_object`는 합쳐 **최대 20개**.
- 복사 위치는 `/mnt/workspace/inputs/...`처럼 작업 디렉터리 아래가 안전합니다. `/mnt/inputs/`처럼 `/mnt` 아래 새 폴더는 `s3_copy_error`가 날 수 있습니다.
- 파일명 규칙이 엄격합니다. `Q3 report.xlsx`, `a+b.txt`는 거절되고, `a(1).txt`는 허용됩니다.
- 버킷은 세션을 만드는 **같은 계정**의 general purpose bucket이어야 합니다. directory bucket, table bucket, access point alias는 거절됩니다.
- 에이전트에 `agent_toolset_20260401`의 `read`가 켜져 있어야 합니다.
- S3 접근은 **session role이 아니라 tool runner role**이 합니다. session role에는 S3 권한이 필요 없습니다.
- 호출자는 각 S3 객체 ARN에 대해 `bedrock:CreateAnthropicSession`이 있어야 합니다. 이 검사는 “누가 그 파일을 이름 붙일 수 있는지”만 보고, 세션에 S3 접근을 주지는 않습니다.
- 마운트/복사 실패는 세션 생성 오류가 아니라 `session.error`로 옵니다.

복사 동작:

- 객체는 한 번 복사되고, 이후 S3 원본이 바뀌어도 복사본은 따라가지 않습니다.
- 컨테이너가 새로 뜨고 그 경로에 파일이 없으면, 그때의 S3 객체에서 다시 복사합니다.
- 경로에 파일이 이미 있으면 그대로 둡니다. session storage에 남은 편집본이 있으면 그 편집본이 유지됩니다.

근거: [Use S3 folders and files](https://docs.aws.amazon.com/bedrock/latest/userguide/claude-managed-agents-bedrock-s3-folders-and-files.html)

## 방법 3. S3 폴더 마운트 (`s3_mount`)

여러 파일을 폴더로 줄 때 씁니다. 세션 `resources`에 폴더를 붙이면, 컨테이너가 시작될 때마다 `mount_path`에 마운트됩니다.

```json
{
  "type": "s3_mount",
  "s3_uri": "s3://amzn-s3-demo-bucket/inputs/{session_id}/",
  "region": "us-west-2",
  "mount_path": "/mnt/inputs",
  "mount_as": "read_only"
}
```

출력 폴더 예:

```json
{
  "type": "s3_mount",
  "s3_uri": "s3://amzn-s3-demo-bucket/outputs/{session_id}/",
  "region": "us-west-2",
  "mount_path": "/mnt/outputs",
  "mount_as": "read_write",
  "is_output": true
}
```

- `mount_as`는 `read_only` 또는 `read_write`이며 기본값이 없습니다.
- `is_output: true`는 `read_write`에서만 쓸 수 있고, 모델에게 완성물을 그 폴더에 두라고 알립니다.
- `{session_id}`는 `s3_uri`의 **폴더 이름 전체**로만 쓸 수 있습니다. `{SESSION_ID}`나 `outputs-{session_id}/`는 거절됩니다. `mount_path`에는 쓸 수 없습니다.
- 폴더 `mount_path`는 `/mnt/`로 시작하고, `/mnt/workspace` 안이면 안 됩니다.
- 아직 객체가 없는 S3 폴더도 빈 폴더로 마운트됩니다.
- 에이전트 `skills`에도 `s3_mount`를 쓸 수 있습니다. 이 경우 항상 read-only이고 `mount_as`를 받지 않습니다.

세션 격리:

모든 세션이 같은 tool runner role로 돌기 때문에, 마운트만으로는 세션이 갈라지지 않습니다. IAM이 가릅니다. AgentCore Runtime V2는 컨테이너 자격 증명에 `aws:AgentCoreRuntimeSourceSid`를 넣고, 서비스는 `{session_id}`를 같은 값으로 채웁니다. tool runner role 정책에 `${aws:AgentCoreRuntimeSourceSid}`를 쓰면 각 세션이 자기 폴더만 봅니다.

`read_write` 마운트는 일반 폴더가 아닙니다.

- 파일 생성, 전체 교체, 삭제는 됩니다. 파일이 닫힐 때 S3에 반영됩니다.
- append, 부분 수정, rename은 안 됩니다. `mv`, `sed -i`, `chmod`, `git`이 실패합니다.
- xlsx, docx, pptx, zip은 마운트 위에서 제자리 저장이 안 됩니다. 작업 디렉터리에서 만든 뒤 `cp`로 넣습니다.
- 내장 `write`/`edit`는 파일 전체를 다시 쓰므로 동작합니다.
- 마운트된 스크립트는 `./script`로 실행하지 말고 `bash`/`python3`에 넘깁니다.

복사된 `s3_object` 파일은 컨테이너 안의 일반 파일이므로, 위 제약은 폴더 마운트에만 해당합니다.

## 방법 4. 샌드박스에 이미 있는 경로를 알려주기 (`sandbox_path`)

서비스가 파일을 넣거나 마운트하지는 않습니다. tool runner에 이미 있는 파일/폴더를 모델에게 알려줍니다. 경로가 실제로 있는지도 검사하지 않습니다.

```json
{
  "resources": [
    {
      "type": "sandbox_path",
      "path": "/opt/reference-data",
      "description": "Rate tables, refreshed with each image build",
      "instructions": "Read these. Never change them."
    },
    { "type": "sandbox_path", "path": "/mnt/workspace/out", "is_output": true }
  ]
}
```

파일을 넣는 방법은 환경에 따라 다릅니다.

- 이미지에 포함
- self-hosted 머신의 작업 디렉터리에 미리 두기
- AgentCore Runtime에 Amazon S3 Files 또는 EFS 마운트

S3 Files/EFS는 Runtime 단위 공유 스토리지입니다. Runtime의 모든 세션이 같은 데이터를 볼 수 있으므로, 세션별 격리가 필요하면 `s3_mount` + 세션별 폴더를 쓰라고 AWS가 명시합니다.

근거: [Add tools and skills](https://docs.aws.amazon.com/bedrock/latest/userguide/claude-managed-agents-bedrock-tools.html)

## Session storage란

AgentCore Runtime이 idle timeout 뒤 컨테이너를 멈추면, 다음 턴은 **새 컨테이너**에서 시작합니다. session storage가 없으면 이전 컨테이너의 파일은 사라집니다. session storage를 켜면 AgentCore가 세션용 볼륨을 유지하고, 그 세션이 받는 모든 컨테이너에 같은 경로로 다시 마운트합니다.

중요한 점:

- **Runtime 설정**입니다. agent나 session API 필드가 아닙니다.
- CMA 세션 하나의 수명 동안 AgentCore runtime session도 하나이므로, 컨테이너가 바뀌어도 같은 파일을 봅니다.
- 파일을 업로드하는 기능이 아닙니다. 이미 작업 폴더에 있는 파일을 유지합니다.
- self-hosted tool runner에는 해당하지 않습니다. self-hosted는 머신/컨테이너 디스크가 곧 작업 공간입니다.

CMA 문서의 위치:

- [Add tools and skills](https://docs.aws.amazon.com/bedrock/latest/userguide/claude-managed-agents-bedrock-tools.html): 컨테이너가 교체되면 파일이 사라지고, session storage가 세션 파일을 컨테이너 사이에 유지한다고 안내. 세션보다 오래 남겨야 하면 S3 폴더 또는 S3 Files.
- [Console sessions](https://docs.aws.amazon.com/bedrock/latest/userguide/claude-managed-agents-bedrock-console-sessions.html): Runtime Quick create의 Filesystem configuration에서 Session storage를 켤 수 있음. EFS / S3 Files access point도 추가 가능하며, 이 파일시스템은 VPC가 필요.
- [Clean up](https://docs.aws.amazon.com/bedrock/latest/userguide/claude-managed-agents-bedrock-cleanup.html): 컨테이너 파일시스템은 컨테이너가 멈추면 사라짐. S3에 쓴 파일은 남음. 아카이브는 이벤트를 남기고 컨테이너 파일은 남기지 않음.

AgentCore 쪽 상세:

- [File system configurations](https://docs.aws.amazon.com/bedrock-agentcore/latest/devguide/runtime-filesystem-configurations.html)
- [AgentCore quotas — Session storage limits](https://docs.aws.amazon.com/bedrock-agentcore/latest/devguide/bedrock-agentcore-limits.html)
- 예제: AWS 문서의 `session-storage`, 그리고 [aws-samples session storage](https://github.com/aws-samples/anthropic-on-aws/tree/main/claude-managed-agents-for-amazon-bedrock/2_agent_features/2_5_session_storage)

### 켜는 방법

Runtime 생성/업데이트 시:

```json
{
  "platformVersion": "V2",
  "filesystemConfigurations": [
    { "sessionStorage": { "mountPath": "/mnt/workspace" } }
  ]
}
```

CLI 예:

```bash
--filesystem-configurations '[{"sessionStorage": {"mountPath": "/mnt/workspace"}}]'
```

`/mnt/workspace`는 세션이 `working_directory`를 지정하지 않았을 때의 기본 작업 디렉터리입니다.

마운트 경로 규칙(AgentCore):

- `/mnt/` 아래 **한 단계**만 허용. 예: `/mnt/workspace`, `/mnt/data`
- 패턴: `/mnt/[a-zA-Z0-9._-]+/?`
- 길이 6–200자
- Runtime당 파일시스템 설정은 최대 5개, session storage는 최대 1개
- microVM Runtime 전용. VPC는 필요 없음

콘솔에서는 Claude Managed Agents → Create session → AgentCore Runtime → Quick create runtime → Filesystem configuration → Session storage.

### 수명 주기

1. 세션의 첫 호출: 새 컴퓨트가 뜨고, 마운트 경로는 빈 디렉터리로 시작합니다.
2. 에이전트가 파일을 씀: 일반 파일시스템처럼 동작하고, 데이터는 백그라운드에서 내구성 스토리지로 복제됩니다.
3. 컨테이너 중지: 정상 종료 시 아직 안 내려간 쓰기를 flush합니다. 비정상 종료면 최근 쓰기를 잃을 수 있습니다.
4. 같은 세션의 다음 턴: 새 컨테이너가 뜨고, 저장된 파일시스템이 복원됩니다.

삭제/초기화되는 경우:

- 세션을 **14일** 동안 호출하지 않음
- AgentCore Runtime **버전 업데이트**(이미지 교체 포함). 다음 호출에서 새 파일시스템
- Runtime 또는 endpoint 삭제
- CMA 세션 삭제 시 컨테이너와 마운트는 멈추고, session storage는 그 세션에 묶여 있음. 세션 밖·다른 세션과 공유하려면 S3를 씀

아카이브는 대화 이벤트를 남기지만 컨테이너 파일은 남기지 않습니다. S3 폴더/파일이 있는 세션을 아카이브하면 컨테이너를 바로 멈추라고 AgentCore에 요청합니다.

### 파일시스템 의미

session storage는 일반 Linux 파일시스템에 가깝습니다. `git`, `npm`, `pip`가 동작하고, rename/`chmod`도 됩니다. 이 점이 S3 `read_write` 마운트와 다릅니다.

지원: 일반 파일, 디렉터리, symlink, read/write/rename/delete.

미지원: hard link, device/FIFO/socket, xattr, fallocate. 세션 간 파일 잠금은 유지되지 않습니다. 권한은 저장되지만 세션 안에서는 강제되지 않습니다. 샘플 기준으로 마운트는 `ext4`, root 소유, mode 755이고, 도구 사용자 65534는 쓸 수 있습니다.

유지되지 않는 것: 마운트 경로 밖. 예: `/tmp`, 명령이 설치한 패키지(작업 폴더 밖), 실행 중 프로세스.

### 한도

| 한도 | 값 | 조정 |
|------|----|------|
| 세션당 최대 용량 | 1 GB | 불가 |
| 파일시스템 메타데이터 | 약 50 MB (파일 약 10만–20만 개) | 불가 |
| 디렉터리 깊이 | 200 | 불가 |
| 파일 이름 | 255 bytes | 불가 |
| symlink 대상 | 4,095 bytes | 불가 |

CMA 컨테이너 자체 한도와도 겹칩니다. AgentCore Runtime의 tool runner 컨테이너는 시작 후 최대 8시간입니다. idle timeout은 CloudFormation 템플릿 기본 15분입니다.

### session storage와 S3를 같이 쓸 때

권장 조합:

| 목적 | 어디에 두나 |
|------|-------------|
| 이번 세션의 작업 파일, 중간 산출물 | session storage의 `/mnt/workspace` |
| 사용자가 올린 입력 파일 | S3에 올린 뒤 `s3_object`로 `/mnt/workspace/inputs/`에 복사 |
| 세션이 끝나도 남겨야 하는 결과 | `s3_mount` `read_write` + `is_output`, 경로 예: `/mnt/outputs` |
| 여러 세션이 읽는 참고 데이터 | `s3_mount` `read_only`, 또는 Runtime의 S3 Files/EFS. 공유 스토리지는 세션 격리가 약함 |

`s3_object`와 session storage가 같이 있으면, 컨테이너가 다시 떠도 경로에 파일이 남아 있는 한 복사본을 덮어쓰지 않습니다. 에이전트가 고친 입력 파일이 유지됩니다.

xlsx/docx처럼 S3 마운트에서 제자리 저장이 안 되는 파일은 session storage의 작업 디렉터리에서 만들고, 완성본만 S3 출력 폴더로 `cp`합니다.

## S3 오류

세션 생성 시:

| 보낸 내용 | 결과 |
|-----------|------|
| self-hosted 세션의 S3 항목 | 400. AgentCore Runtime이 필요 |
| Runtime platform V1 + session role이 Runtime을 읽을 수 있음 | 400. V2 필요 |
| 잘못된 이름/경로/Region, 한도 초과 | 400. 필드와 규칙을 메시지에 표시 |
| `s3_mount`에 `mount_as` 없음 | 400 |

컨테이너 기동 시 `session.error`:

| `error.type` | 확인할 것 |
|--------------|-----------|
| `s3_access_denied_error` | tool runner role의 S3/KMS, 버킷 정책, 같은 계정 버킷. 목록 권한이 없으면 없는 객체도 access denied로 보임 |
| `s3_not_found_error` | 버킷 또는 `s3_object`의 객체 |
| `s3_mount_error` | `region`, Runtime V2, S3용 이미지. `path`가 `null`이면 컨테이너가 제시간에 준비되지 않음 |
| `s3_copy_error` | 아카이브 스토리지 클래스 여부, `mount_path`에 도구 사용자가 쓸 수 있는지, 크기 한도 |
| `mount_path_conflict_error` | Runtime의 기존 마운트와 경로가 겹침. 재시도로 안 풀림 |
| `working_directory_error` | 작업 디렉터리를 만들 수 없음. 재시도로 안 풀림 |

S3 항목이 있는 세션에 이벤트를 보내면 컨테이너를 기다리지 않고 수락합니다. 실패는 모델 호출 전에 `session.error`로만 옵니다. 턴이 대기 중이었다면 `idle` + `stop_reason.retries_exhausted`로 끝나고, `user.interrupt`가 아닌 다음 이벤트가 컨테이너를 다시 띄워 모든 항목을 재시도합니다.

## 방법 선택

| 목적 | 권장 방법 | self-hosted | AgentCore Runtime |
|------|-----------|-------------|-------------------|
| 작은 PDF/텍스트/이미지를 모델이 바로 읽게 | `user.message`의 `document`/`image` | 가능 | 가능 |
| 세션에 사용자 파일 1개 전달 | S3 업로드 후 `s3_object` | 불가 | V2 필요 |
| 폴더 단위 입력/출력 | `s3_mount` | 불가 | V2 필요 |
| 이미지·머신에 이미 있는 파일 | `sandbox_path` | 가능 | 가능 |
| 컨테이너 교체 뒤에도 작업 파일 유지 | Runtime session storage | 해당 없음. 호스트 디스크가 유지 | microVM + session storage |
| 세션 종료 후에도 파일 유지 | S3 `s3_mount` 또는 S3 Files | 호스트/별도 저장소 | 가능 |
| Anthropic Files API / `file_id` | 사용 불가 | — | — |

docx/xlsx/csv처럼 document 블록이 받지 않는 파일은, 메시지 inline이 아니라 샌드박스 파일로 두고 에이전트 도구가 읽게 하는 쪽이 AWS 문서와 맞습니다.

## 이 프로젝트와의 관계

현재 설정 (`application/config.json`):

- `claude_managed_environment_id`: `arn:aws:bedrock:us-west-2:262976740991:project/default/anthropic-self-hosted`
- `s3_bucket`: `storage-for-rag-project-262976740991-us-west-2`

현재 코드:

- `application/claude_agent.py`의 `run_managed_session`은 세션을 만든 뒤 `user.message`에 **텍스트만** 보냅니다.
- 세션 생성 kwargs에 `resources`가 없습니다.
- `application/api/routes_stubs.py`의 `/api/files/upload`는 501 stub입니다.
- Skill은 샌드박스 마운트 대신 `SKILL.md`를 프롬프트에 넣습니다.

따라서 지금 구성에서는:

1. **바로 가능한 것**: 작은 PDF/텍스트/이미지를 `document`/`image` 블록으로 메시지에 넣는 방식.
2. **S3 `s3_object`/`s3_mount`와 session storage**: environment를 AgentCore Runtime V2로 바꾸고, S3용 tool runner 이미지, tool runner role S3 권한, Runtime의 session storage 설정이 있어야 합니다.
3. **self-hosted 유지**: Files API가 없으므로, 파일을 tool runner가 볼 수 있는 경로에 두고 `sandbox_path`로 알려주거나, 작은 문서만 메시지에 넣는 방식이 됩니다. 이 경우 파일 유지는 tool runner 호스트/컨테이너 디스크에 달렸고, AgentCore session storage는 쓰지 않습니다.

Runtime으로 바꿀 때의 프로젝트 메모는 [README의 AgentCore Runtime으로 바꾸기](README.md#agentcore-runtime으로-바꾸기)를 보세요. session storage와 S3 마운트를 쓰려면 Runtime을 **V2**로 만들고, S3를 쓸 때는 S3용 이미지를 써야 합니다.

## 참고 문서

- [Claude Managed Agents for Amazon Bedrock](https://docs.aws.amazon.com/bedrock/latest/userguide/claude-managed-agents-bedrock.html)
- [Preview availability and limitations](https://docs.aws.amazon.com/bedrock/latest/userguide/claude-managed-agents-bedrock-limitations.html)
- [REST API reference](https://docs.aws.amazon.com/bedrock/latest/userguide/claude-managed-agents-bedrock-api-reference.html)
- [Sessions, events, and results](https://docs.aws.amazon.com/bedrock/latest/userguide/claude-managed-agents-bedrock-sessions.html)
- [Use S3 folders and files](https://docs.aws.amazon.com/bedrock/latest/userguide/claude-managed-agents-bedrock-s3-folders-and-files.html)
- [Add tools and skills](https://docs.aws.amazon.com/bedrock/latest/userguide/claude-managed-agents-bedrock-tools.html)
- [Work with sessions in the console](https://docs.aws.amazon.com/bedrock/latest/userguide/claude-managed-agents-bedrock-console-sessions.html)
- [Run the tool runner in a self-hosted environment](https://docs.aws.amazon.com/bedrock/latest/userguide/claude-managed-agents-bedrock-self-hosted.html)
- [Clean up resources](https://docs.aws.amazon.com/bedrock/latest/userguide/claude-managed-agents-bedrock-cleanup.html)
- [Claude Managed Agents reference (limits)](https://docs.aws.amazon.com/bedrock/latest/userguide/claude-managed-agents-bedrock-reference.html)
- [AgentCore file system configurations](https://docs.aws.amazon.com/bedrock-agentcore/latest/devguide/runtime-filesystem-configurations.html)
- [AgentCore quotas](https://docs.aws.amazon.com/bedrock-agentcore/latest/devguide/bedrock-agentcore-limits.html)
- [Events (Amazon Bedrock) — Claude API](https://platform.claude.com/docs/en/api/beta/bedrock/sessions/events)
- [Claude Managed Agents for Amazon Bedrock — Claude Platform](https://platform.claude.com/docs/en/managed-agents/amazon-bedrock)
