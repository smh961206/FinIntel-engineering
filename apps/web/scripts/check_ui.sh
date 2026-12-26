#!/usr/bin/env bash
# 只从临时静态包加载页面。测试脚本拦截请求并返回合成数据。
set -e
cd "$(dirname "$0")/.."
root="$(pwd)"
python="$root/../../backend/.venv/bin/python"
"$python" scripts/browser_preflight.py
out="$(mktemp -d "${TMPDIR:-/tmp}/finintel-ui.XXXXXX")"
echo "本次界面验收目录 $out"
export FININTEL_UI_BUNDLE="$out/web" PROMPTS_WEB_DIST="$out/web" FININTEL_UI_SCREENSHOTS="$out"
pnpm exec vite build --outDir "$out/web"
failed=0
for name in notifications_browser live_ai_browser loading_browser control_styles overview tasks_browser task_detail_browser glossary_browser external_services_browser read_feedback web_optimizations date_range prompts_browser tab_navigation; do
  script="scripts/test_$name.py"
  case "$name" in
    loading_browser) args=("$out/web" "$out");;
    notifications_browser|control_styles|overview|read_feedback|web_optimizations|tab_navigation) args=("$out/web");;
    date_range) script="scripts/test_web_optimizations.py"; args=("$out/web" --date-range);;
    tasks_browser|task_detail_browser) args=("$out");;
    *) args=();;
  esac
  if "$python" "$script" "${args[@]}" >"$out/$name.log" 2>&1; then
    printf '通过 %s\n' "$name"
  else
    printf '失败 %s，详见 %s/%s.log\n' "$name" "$out" "$name"
    failed=1
  fi
done
exit "$failed"
