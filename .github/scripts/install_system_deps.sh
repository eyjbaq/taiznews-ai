#!/usr/bin/env bash
set -Eeuo pipefail

# System dependencies required by taiznews-ai.
PACKAGES=(
  ffmpeg
  libraqm-dev
  libfreetype6-dev
  libharfbuzz-dev
  libfribidi-dev
)

# Executables can be overridden to support isolated testing.
APT_GET="${APT_GET:-apt-get}"
DPKG="${DPKG:-dpkg}"
DPKG_QUERY="${DPKG_QUERY:-dpkg-query}"
SUDO="${SUDO:-sudo}"
TIMEOUT_BIN="${TIMEOUT_BIN:-timeout}"
PGREP="${PGREP:-pgrep}"
DATE_BIN="${DATE_BIN:-date}"
PYTHON_BIN="${PYTHON_BIN:-python}"

FFMPEG="${FFMPEG:-ffmpeg}"
FFPROBE="${FFPROBE:-ffprobe}"

# Per-operation limits, in seconds.
UPDATE_TIMEOUT=120
DOWNLOAD_TIMEOUT=220
INSTALL_TIMEOUT=180
RECOVERY_TIMEOUT=120
VERIFY_COMMAND_TIMEOUT=8
VERIFY_BUDGET=45

DOWNLOAD_ATTEMPTS=2
KILL_AFTER=5
PROCESS_WAIT_SECONDS=5

# 21-minute internal deadline, leaving 60 seconds inside the 22-minute step.
DEADLINE_SECONDS=1260

APT_OPTIONS=(
  -o Acquire::Retries=5
  -o Acquire::http::Timeout=30
  -o Acquire::https::Timeout=30
)

START_SECONDS=$SECONDS
DEADLINE=$((START_SECONDS + DEADLINE_SECONDS))
EXIT_REASON="Completed"
SUMMARY_LINES=()

log() {
  local message="$*"
  local timestamp
  timestamp="$("$DATE_BIN" -u '+%Y-%m-%d %H:%M:%S UTC')"
  local line="[$timestamp] $message"

  printf '%s\n' "$line" >&2
  SUMMARY_LINES+=("$line")
}

die() {
  EXIT_REASON="$*"
  log "ERROR: $EXIT_REASON"
  exit 1
}

write_summary() {
  local rc="$1"
  local line
  local content_line

  [[ -n "${GITHUB_STEP_SUMMARY:-}" ]] || return 0
  [[ -w "$GITHUB_STEP_SUMMARY" ]] || return 0

  {
    printf '### System dependency installation\n\n'
    printf -- '- Result: `%s`\n' "$([[ "$rc" -eq 0 ]] && printf 'success' || printf 'failure')"
    printf -- '- Exit code: `%s`\n' "$rc"
    printf -- '- Reason: %s\n\n' "$EXIT_REASON"
    printf '~~~~\n'

    for line in "${SUMMARY_LINES[@]}"; do
      while IFS= read -r content_line; do
        [[ "$content_line" == '~~~~'* ]] && continue
        printf '%s\n' "$content_line"
      done <<< "$line"
    done

    printf '~~~~\n'
  } >> "$GITHUB_STEP_SUMMARY" || true
}

on_exit() {
  local rc="$1"
  trap - EXIT
  set +e

  if (( rc != 0 )) && [[ "$EXIT_REASON" == "Completed" ]]; then
    EXIT_REASON="Unexpected failure (exit $rc)"
  fi

  log "Script finished with exit code $rc."
  write_summary "$rc"
}

trap 'on_exit "$?"' EXIT

sudo_command() {
  if [[ -n "$SUDO" ]]; then
    "$SUDO" "$@"
  else
    "$@"
  fi
}

ensure_budget() {
  local required="$1"
  local stage="$2"
  local remaining=$((DEADLINE - SECONDS))

  if (( remaining < required )); then
    log "Insufficient time budget for '$stage': ${remaining}s remaining, ${required}s required."
    return 1
  fi

  log "Time budget OK for '$stage': ${remaining}s remaining."
  return 0
}

run_timed() {
  local limit="$1"
  local label="$2"
  shift 2

  local started="$SECONDS"
  local rc=0
  local elapsed

  log "Starting: $label (timeout ${limit}s)."

  if sudo_command "$TIMEOUT_BIN" \
      --signal=TERM \
      --kill-after="${KILL_AFTER}s" \
      "${limit}s" \
      "$@"; then
    rc=0
  else
    rc=$?
  fi

  elapsed=$((SECONDS - started))

  if (( rc == 124 || rc == 137 )); then
    log "TIMEOUT: $label (exit $rc, ${elapsed}s)."
  elif (( rc != 0 )); then
    log "FAILED: $label (exit $rc, ${elapsed}s)."
  else
    log "Completed: $label (${elapsed}s)."
  fi

  return "$rc"
}

capture_timed() {
  local limit="$1"
  local label="$2"
  shift 2

  local started="$SECONDS"
  local output
  local rc=0
  local elapsed

  log "Starting: $label (timeout ${limit}s)."

  if output=$(sudo_command "$TIMEOUT_BIN" \
      --signal=TERM \
      --kill-after="${KILL_AFTER}s" \
      "${limit}s" \
      "$@" 2>&1); then
    rc=0
  else
    rc=$?
  fi

  elapsed=$((SECONDS - started))

  if (( rc == 124 || rc == 137 )); then
    log "TIMEOUT: $label (exit $rc, ${elapsed}s)."
    return "$rc"
  elif (( rc != 0 )); then
    log "FAILED: $label (exit $rc, ${elapsed}s)."
    return "$rc"
  fi

  log "Completed: $label (${elapsed}s)."
  printf '%s' "$output"
}

is_package_process_running() {
  local process_name="$1"
  local rc=0

  if "$PGREP" -x "$process_name" >/dev/null 2>&1; then
    return 0
  else
    rc=$?
  fi

  if (( rc == 1 )); then
    return 1
  fi

  log "Could not inspect process '$process_name' (pgrep exit $rc)."
  return 2
}

check_no_package_processes() {
  local process_name
  local elapsed=0
  local found=0
  local rc=0

  local process_names=(
    apt
    apt-get
    dpkg
    dpkg-deb
  )

  log "Checking that no package-manager processes remain."

  while (( elapsed <= PROCESS_WAIT_SECONDS )); do
    found=0

    for process_name in "${process_names[@]}"; do
      if is_package_process_running "$process_name"; then
        found=1
      else
        rc=$?
        if (( rc == 2 )); then
          return 1
        fi
      fi
    done

    if (( found == 0 )); then
      log "No active apt/dpkg processes found."
      return 0
    fi

    if (( elapsed == PROCESS_WAIT_SECONDS )); then
      break
    fi

    sleep 1
    elapsed=$((elapsed + 1))
  done

  log "Package-manager process still active; refusing to retry or recover."
  return 1
}

apt_update() {
  run_timed "$UPDATE_TIMEOUT" "apt-get update" \
    env DEBIAN_FRONTEND=noninteractive \
    "$APT_GET" "${APT_OPTIONS[@]}" update
}

apt_download() {
  run_timed "$DOWNLOAD_TIMEOUT" "apt-get download-only" \
    env DEBIAN_FRONTEND=noninteractive \
    "$APT_GET" "${APT_OPTIONS[@]}" \
    install --download-only -y "${PACKAGES[@]}"
}

apt_install_local() {
  local label="$1"

  run_timed "$INSTALL_TIMEOUT" "$label" \
    env DEBIAN_FRONTEND=noninteractive \
    "$APT_GET" "${APT_OPTIONS[@]}" \
    install --no-download -y "${PACKAGES[@]}"
}

check_dpkg_audit_empty() {
  local audit_output
  local rc=0

  if audit_output=$(capture_timed "$VERIFY_COMMAND_TIMEOUT" "dpkg audit" "$DPKG" --audit); then
    :
  else
    rc=$?
    log "dpkg --audit failed (exit $rc)."
    return "$rc"
  fi

  if [[ -n "${audit_output//[[:space:]]/}" ]]; then
    log "dpkg --audit reported an incomplete package state:"
    log "$audit_output"
    return 1
  fi

  log "dpkg audit is clean."
  return 0
}

recover_dpkg() {
  local rc=0

  log "Starting the single permitted dpkg recovery attempt."

  if ! check_no_package_processes; then
    return 1
  fi

  if run_timed "$RECOVERY_TIMEOUT" "dpkg --configure -a" \
      env DEBIAN_FRONTEND=noninteractive \
      "$DPKG" --configure -a; then
    :
  else
    rc=$?
    log "dpkg recovery failed (exit $rc); no further recovery will be attempted."
    return "$rc"
  fi

  if check_dpkg_audit_empty; then
    :
  else
    rc=$?
    log "dpkg state is not clean after recovery."
    return "$rc"
  fi

  if check_no_package_processes; then
    return 0
  else
    rc=$?
    log "Package-manager processes remain after dpkg recovery."
    return "$rc"
  fi
}

verify_installation() {
  local rc=0
  local audit_output
  local ffmpeg_output
  local ffprobe_output
  local encoders_output
  local filters_output
  local pillow_output=""
  local ffmpeg_version
  local ffprobe_version
  local package
  local package_status

  log "Verifying installed packages and FFmpeg capabilities."

  if audit_output=$(capture_timed "$VERIFY_COMMAND_TIMEOUT" "final dpkg audit" "$DPKG" --audit); then
    :
  else
    rc=$?
    die "Final dpkg audit failed (exit $rc)."
  fi

  if [[ -n "${audit_output//[[:space:]]/}" ]]; then
    die "Final dpkg audit is not clean: $audit_output"
  fi

  # Verify the actual installation state of every requested package.
  for package in "${PACKAGES[@]}"; do
    if package_status=$(capture_timed "$VERIFY_COMMAND_TIMEOUT" \
        "dpkg-query status: $package" \
        "$DPKG_QUERY" -W '-f=${db:Status-Abbrev}' "$package"); then
      :
    else
      rc=$?
      die "dpkg-query failed for package '$package' (exit $rc)."
    fi

    if [[ "$package_status" != "ii " ]]; then
      die "Package '$package' is not fully installed (status: '$package_status')."
    fi

    log "Package installed: $package."
  done

  if ! command -v "$FFMPEG" >/dev/null 2>&1; then
    die "FFmpeg executable not found in PATH: $FFMPEG"
  fi

  if ! command -v "$FFPROBE" >/dev/null 2>&1; then
    die "FFprobe executable not found in PATH: $FFPROBE"
  fi

  if ffmpeg_output=$(capture_timed "$VERIFY_COMMAND_TIMEOUT" "ffmpeg version" "$FFMPEG" -version); then
    :
  else
    rc=$?
    die "ffmpeg -version failed (exit $rc)."
  fi

  if ffprobe_output=$(capture_timed "$VERIFY_COMMAND_TIMEOUT" "ffprobe version" "$FFPROBE" -version); then
    :
  else
    rc=$?
    die "ffprobe -version failed (exit $rc)."
  fi

  # Avoid head -n 1: with pipefail it can cause SIGPIPE on the producer.
  ffmpeg_version="${ffmpeg_output%%$'\n'*}"
  ffprobe_version="${ffprobe_output%%$'\n'*}"

  if encoders_output=$(capture_timed "$VERIFY_COMMAND_TIMEOUT" "FFmpeg encoders" "$FFMPEG" -hide_banner -encoders); then
    :
  else
    rc=$?
    die "Could not inspect FFmpeg encoders (exit $rc)."
  fi

  if filters_output=$(capture_timed "$VERIFY_COMMAND_TIMEOUT" "FFmpeg filters" "$FFMPEG" -hide_banner -filters); then
    :
  else
    rc=$?
    die "Could not inspect FFmpeg filters (exit $rc)."
  fi

  local encoder
  for encoder in libx264 aac libmp3lame qtrle; do
    if grep -Eq "[[:space:]]${encoder}([[:space:]]|$)" <<< "$encoders_output"; then
      log "Required encoder available: $encoder"
    else
      die "Required FFmpeg encoder missing: $encoder"
    fi
  done

  local filter
  for filter in zoompan amix atempo; do
    if grep -Eq "(^|[[:space:]])${filter}([[:space:]]|$)" <<< "$filters_output"; then
      log "Required FFmpeg filter available: $filter"
    else
      die "Required FFmpeg filter missing: $filter"
    fi
  done

  if pillow_output=$(capture_timed 5 "Pillow version (informational)" \
      "$PYTHON_BIN" -c 'import PIL; print(PIL.__version__)'); then
    log "Pillow version: $pillow_output"
  else
    rc=$?
    log "Pillow version unavailable at this workflow stage (exit $rc); informational only."
  fi

  log "Ubuntu: $(. /etc/os-release && printf '%s' "${PRETTY_NAME:-unknown}")"
  log "FFmpeg: $ffmpeg_version"
  log "FFprobe: $ffprobe_version"
  log "FFmpeg path: $(command -v "$FFMPEG")"
  log "FFprobe path: $(command -v "$FFPROBE")"

  return 0
}

main() {
  local rc=0
  local attempt
  local download_succeeded=0

  log "Starting system dependency installation."
  log "Packages: ${PACKAGES[*]}"
  log "Internal deadline: ${DEADLINE_SECONDS}s."

  # Update: at most two attempts, including the first attempt.
  # Reserve 250s for both update attempts and 990s for all remaining stages.
  if ensure_budget 1230 "apt-get update and remaining installation"; then
    :
  else
    die "Insufficient time budget before apt-get update."
  fi

  for attempt in 1 2; do
    log "apt-get update attempt $attempt/2."

    if apt_update; then
      break
    else
      rc=$?
      log "apt-get update attempt $attempt failed (exit $rc)."

      if check_no_package_processes; then
        :
      else
        die "Cannot safely retry apt-get update: package-manager processes remain or could not be inspected."
      fi

      if (( attempt == 2 )); then
        die "apt-get update failed after 2 attempts (last exit $rc)."
      fi

      # Reserve one more update attempt (125s) plus all downstream work (990s).
      if ensure_budget 1115 "second apt-get update attempt and remaining installation"; then
        :
      else
        die "Insufficient time budget for the second apt-get update attempt."
      fi

      log "apt-get update failure is retryable; preparing the second attempt."
    fi
  done

  # Download-only: timeout and ordinary failures are both retryable.
  # No packages are unpacked or configured during this phase.
  for ((attempt = 1; attempt <= DOWNLOAD_ATTEMPTS; attempt++)); do
    local remaining_downloads=$((DOWNLOAD_ATTEMPTS - attempt + 1))
    local required_budget=$(( \
      remaining_downloads * (DOWNLOAD_TIMEOUT + KILL_AFTER) \
      + INSTALL_TIMEOUT + KILL_AFTER \
      + RECOVERY_TIMEOUT + KILL_AFTER \
      + INSTALL_TIMEOUT + KILL_AFTER \
      + VERIFY_BUDGET \
    ))

    if ensure_budget "$required_budget" "download attempt $attempt"; then
      :
    else
      die "Insufficient time budget for download attempt $attempt."
    fi

    log "Download attempt $attempt/$DOWNLOAD_ATTEMPTS."

    if apt_download; then
      download_succeeded=1
      break
    else
      # Capture the actual command status before executing anything else.
      rc=$?
      log "Download attempt $attempt failed (exit $rc)."

      # This check also applies after timeout exits 124/137.
      if check_no_package_processes; then
        :
      else
        die "Cannot safely retry download: package-manager processes remain or could not be inspected."
      fi

      if (( attempt == DOWNLOAD_ATTEMPTS )); then
        die "Download failed after $DOWNLOAD_ATTEMPTS attempts (last exit $rc)."
      fi

      log "Download failure is retryable; preparing the next attempt."
    fi
  done

  (( download_succeeded == 1 )) || die "Package download did not complete."

  # Initial local installation.
  if ensure_budget 540 "initial local installation and possible recovery"; then
    :
  else
    die "Insufficient time budget before package installation."
  fi

  if apt_install_local "apt-get local installation"; then
    :
  else
    rc=$?

    # Installation timeouts and signal terminations are deliberately fail-fast.
    if (( rc == 124 || rc > 128 )); then
      die "Package installation timed out or was signal-terminated (exit $rc); refusing dpkg recovery."
    fi

    log "Package installation failed normally (exit $rc); checking recovery safety."

    if ensure_budget 355 "dpkg recovery, one installation retry, and verification"; then
      :
    else
      die "Insufficient time budget for safe package recovery."
    fi

    if check_no_package_processes; then
      :
    else
      die "Cannot safely recover: package-manager processes remain or could not be inspected."
    fi

    if recover_dpkg; then
      :
    else
      rc=$?
      die "dpkg recovery failed (exit $rc)."
    fi

    if ensure_budget 230 "single local installation retry and verification"; then
      :
    else
      die "Insufficient time budget for the single installation retry."
    fi

    if apt_install_local "apt-get local installation retry"; then
      :
    else
      rc=$?

      if (( rc == 124 || rc > 128 )); then
        die "Package installation retry timed out or was signal-terminated (exit $rc); no further recovery."
      fi

      die "Package installation retry failed (exit $rc); no further recovery."
    fi
  fi

  if ensure_budget "$VERIFY_BUDGET" "final verification"; then
    :
  else
    die "Insufficient time budget for final verification."
  fi

  verify_installation || die "Final verification failed."

  log "All system dependencies installed and verified successfully."
}

main "$@"
