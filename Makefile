# Usage:
#   make label "Hello World"          print a label (or: make label TEXT="Hello World")
#   make label "Bin 7" FLAGS="-n 3"   extra CLI flags
#   make preview "Hello World"        lay out only, write preview.png
#   make status                       list printers and loaded tape
#   make label "x" PRINTER=2730        pick a printer (model, serial or tape width like 24mm)
#   make run-mcp                      run the MCP server (stdio)
#   make run-keepalive                keep the printer awake (foreground loop)
#   make install-keepalive / uninstall-keepalive   same, as a launchd agent

KEEPALIVE_SECS ?= 1200
PLIST := com.brotherkeeper.keepalive.plist
LAUNCH_AGENTS := $(HOME)/Library/LaunchAgents
FLAGS ?=
PRINTER ?=
PFLAG := $(if $(PRINTER),-P "$(PRINTER)")
comma := ,

# Let `make label "some text"` work: treat the words after the target as text.
ifneq ($(filter $(firstword $(MAKECMDGOALS)),label label-set preview),)
  ARGS := $(wordlist 2,$(words $(MAKECMDGOALS)),$(MAKECMDGOALS))
  TEXT ?= $(ARGS)
  # Swallow the text "targets" (works even when they contain spaces).
  .DEFAULT:
	@:
endif

.DEFAULT_GOAL := help

.PHONY: help install label label-set preview status calibrate run-mcp run-keepalive install-keepalive uninstall-keepalive

help: ## list targets
	@grep -E '^[a-z-]+:.*## ' $(MAKEFILE_LIST) | awk 'BEGIN {FS = ":.*## "} {printf "  \033[36mmake %-20s\033[0m %s\n", $$1, $$2}'

install: ## install dependencies (uv sync)
	uv sync

label: ## print a label: make label "text"  [PRINTER=2730|24mm] [FLAGS="-n 3"]
	@test -n "$(TEXT)" || { echo 'usage: make label "text"'; exit 2; }
	uv run label $(PFLAG) $(FLAGS) -- "$(TEXT)"

label-set: ## print many labels in one job: make label-set a b c  (or "Shelf A, Shelf B")
	@test -n "$(TEXT)" || { echo 'usage: make label-set a b c   or   make label-set "Shelf A, Shelf B"'; exit 2; }
	uv run label $(PFLAG) $(FLAGS) $(if $(findstring $(comma),$(TEXT)),--split "$(comma)" -- "$(TEXT)",-- $(foreach w,$(TEXT),"$(w)"))

preview: ## write preview.png without printing: make preview "text"
	@test -n "$(TEXT)" || { echo 'usage: make preview "text"'; exit 2; }
	uv run label $(PFLAG) --dry-run --preview preview.png $(FLAGS) -- "$(TEXT)"
	@echo "wrote preview.png"

status: ## list attached printers and their loaded tape
	uv run label --list

calibrate: ## print calibration rulers/target for a printer: make calibrate PRINTER=...
	uv run label $(PFLAG) --calibrate

run-mcp: ## run the MCP server (stdio)
	uv run brotherkeeper-mcp

run-keepalive: ## keep the printer awake (foreground loop)
	@echo "pinging printer every $(KEEPALIVE_SECS)s (Ctrl-C to stop)"
	@while true; do date "+%F %T $$(uv run label --keepalive 2>&1)"; sleep $(KEEPALIVE_SECS); done

install-keepalive: install ## keep the printer awake via a launchd agent
	sed 's#__BROTHERKEEPER_DIR__#$(CURDIR)#' contrib/$(PLIST) > $(LAUNCH_AGENTS)/$(PLIST)
	launchctl bootstrap gui/$$(id -u) $(LAUNCH_AGENTS)/$(PLIST)

uninstall-keepalive: ## remove the launchd agent
	-launchctl bootout gui/$$(id -u)/com.brotherkeeper.keepalive
	rm -f $(LAUNCH_AGENTS)/$(PLIST)
