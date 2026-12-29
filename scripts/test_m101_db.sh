#!/bin/bash
# 仅使用独立临时容器、随机端口和合成口令。
set -euo pipefail
cd "$(dirname "$0")/../backend"
unset PGHOSTADDR PGSERVICE PGSERVICEFILE PGOPTIONS
export PATH="$PWD/.venv/bin:$PATH"
export PYTHONPATH="$PWD/src"
image=$(awk '/image:/{print $2}' ../deploy/db/m002-test-compose.yaml)
POSTGRES_PASSWORD=$(python -c 'import secrets; print(secrets.token_hex(24))')
export POSTGRES_PASSWORD
container=$(docker run --pull=never --rm -d -p 127.0.0.1::5432 \
  --tmpfs /var/lib/postgresql/data --tmpfs /run/secrets \
  -e POSTGRES_DB=finintel -e POSTGRES_PASSWORD \
  -v "$PWD/../deploy/db/10-bootstrap.sh:/docker-entrypoint-initdb.d/10-bootstrap.sh:ro" \
  "$image" bash -ec '
    for role in owner app collector backup; do
      printf "%s" "$POSTGRES_PASSWORD-$role" >"/run/secrets/db_$role"
    done
    exec docker-entrypoint.sh postgres')
trap 'docker stop "$container" >/dev/null' EXIT
port=$(docker port "$container" 5432/tcp | cut -d: -f2)
export PGHOST=127.0.0.1 PGPORT="$port" PGDATABASE=finintel PGUSER=finintel_owner
export PGPASSWORD="$POSTGRES_PASSWORD-owner"
for i in {1..40}; do
  if pg_isready -q; then break; fi
  sleep 1
done
psql -XAtc "SHOW server_version" | grep '^17\.'
export FININTEL_DATABASE_URL="postgresql+psycopg://finintel_owner@127.0.0.1:$port/finintel"
export FININTEL_MAINTENANCE_DSN="postgresql://finintel_owner@127.0.0.1:$port/finintel"
alembic upgrade m101_0001
psql -X -v ON_ERROR_STOP=1 <<'SQL'
WITH creator AS (INSERT INTO finintel.creators(name) VALUES ('fixture') RETURNING id)
INSERT INTO finintel.platform_accounts(creator_id,platform,external_uid,room_id)
SELECT id,'douyin','sec-fixture','123' FROM creator;
SQL
if alembic upgrade head 2>/dev/null; then
  echo "旧抖音房间标识有歧义时迁移未停止" >&2
  exit 1
fi
psql -XAtc "SELECT version_num='m101_0001' AND (SELECT room_id='123'
  FROM finintel.platform_accounts WHERE external_uid='sec-fixture')
  FROM finintel.alembic_version" | grep -x t
# 仅修正本脚本在临时容器中创建的测试样本。
psql -X -v ON_ERROR_STOP=1 -c "UPDATE finintel.platform_accounts SET room_id=NULL
  WHERE external_uid='sec-fixture'"
# 只在可逆区间验证绑定和角色回退。m103_0001 起词库禁止降级。
alembic upgrade m102_0002
psql -X -v ON_ERROR_STOP=1 -c "UPDATE finintel.platform_accounts SET web_rid='222'
  WHERE external_uid='sec-fixture'"
if alembic downgrade m101_0001 2>/dev/null; then
  echo "已有绑定信息时降级未停止" >&2
  exit 1
fi
psql -XAtc "SELECT version_num='m102_0002' AND EXISTS (
  SELECT FROM finintel.platform_accounts WHERE external_uid='sec-fixture' AND web_rid='222')
  FROM finintel.alembic_version" | grep -x t
psql -X -v ON_ERROR_STOP=1 -c "UPDATE finintel.platform_accounts SET web_rid=NULL
  WHERE external_uid='sec-fixture'"
psql -X -v ON_ERROR_STOP=1 -c "INSERT INTO finintel.platform_credentials
  (platform, ciphertext, key_id, state) VALUES ('bilibili','fixture','v1','VALID')"
alembic downgrade m003_0001
psql -XAtc "SELECT NOT has_any_column_privilege('finintel_collector',
  'finintel.platform_credentials','SELECT,INSERT,UPDATE')
  AND has_column_privilege('finintel_app','finintel.platform_credentials','ciphertext','INSERT')
  AND NOT has_column_privilege('finintel_app','finintel.platform_credentials','ciphertext','SELECT')" | grep -x t
# 仅修改本次临时容器，模拟不存在专用登录角色的旧卷。
docker exec "$container" psql -X -U postgres -d finintel -v ON_ERROR_STOP=1 \
  -c "ALTER ROLE finintel_collector RENAME TO previous_test_role"
if alembic upgrade head 2>/dev/null; then
  echo "缺失角色时迁移未被拒绝" >&2
  exit 1
fi
docker exec -e POSTGRES_USER=postgres "$container" bash \
  /docker-entrypoint-initdb.d/10-bootstrap.sh --collector-only
alembic upgrade head
alembic check
python -m finintel.db.maintenance apply-queue-schema
python -m finintel.db.maintenance grant-runtime
python -m finintel.db.maintenance verify
psql -XAtc "SELECT ciphertext='fixture'::bytea FROM finintel.platform_credentials
  WHERE platform='bilibili'" | grep -x t
python -m finintel.db.maintenance grant-runtime
python -m finintel.db.maintenance grant-runtime
export M101_TEST_PORT="$port"
python -m pytest -q tests/integration/test_collector_credentials.py
if [[ "${M101_JOINT:-0}" == 1 ]]; then
  PYTHONPATH="$PYTHONPATH:$PWD/tests/integration:$PWD/../scripts" \
    uv run --offline --isolated --frozen --extra browser python -m pytest -c pyproject.toml -q ../scripts/m101_joint.py
fi
if [[ "${M101_BROWSER:-0}" == 1 ]]; then
  uv run --offline --isolated --frozen --extra browser python ../scripts/m101_creator_browser.py
fi
if alembic downgrade m101_0001 2>/dev/null; then
  echo "已有绑定信息时降级未停止" >&2
  exit 1
fi
psql -XAtc "SELECT version_num='m109_0001' AND EXISTS (
  SELECT FROM finintel.platform_accounts WHERE web_rid='222')
  FROM finintel.alembic_version" | grep -x t
psql -X -v ON_ERROR_STOP=1 -c "GRANT SELECT ON finintel.tasks TO finintel_collector"
if python -m finintel.db.maintenance verify 2>/dev/null; then
  echo "越权访问未被拒绝" >&2
  exit 1
fi
psql -X -v ON_ERROR_STOP=1 -c "REVOKE SELECT ON finintel.tasks FROM finintel_collector"
python -m finintel.db.maintenance verify
