SHELL=/bin/bash

.DEFAULT_GOAL := help

# The vault password file, if it exists. Falls back to a prompt so a colleague
# without it can still run the playbook the old way. See README, "Vault".
VAULT_FILE ?= $(HOME)/.ansible/vault-pass-vps1
VAULT_ARGS := $(if $(wildcard $(VAULT_FILE)),--vault-password-file $(VAULT_FILE),--ask-vault-pass)

## provision-prod: Provisions the production web environment
.PHONY: provision-prod
provision-prod:
	ansible-playbook --limit production -i hosts playbook.yml $(VAULT_ARGS) $(ARGS)

## provision-prod-dry: Reports what would change, changes nothing
.PHONY: provision-prod-dry
provision-prod-dry:
	ansible-playbook --limit production -i hosts playbook.yml --check --diff $(VAULT_ARGS) $(ARGS)

## set-private-checklist-password: Sets mark-debian's local login passphrase in the vault
.PHONY: set-private-checklist-password
set-private-checklist-password:
	python3 scripts/private-checklist-set-password $(ARGS)

## syntax-check: Parses the playbook without touching the host
.PHONY: syntax-check
syntax-check:
	ansible-playbook -i hosts playbook.yml --syntax-check

## lint: Checks every file we own
.PHONY: lint
lint:
	ansible-lint

## update-collections: Installs the collections the playbook needs
.PHONY: update-collections
update-collections:
	# Collections go to the user's home: the system path belongs to the distro
	# package and cannot be written without root.
	ansible-galaxy collection install -r requirements.yml -p ~/.ansible/collections

## help:		Print this message
.PHONY: help
help: Makefile
	@sed -n 's/^##//p' $<
