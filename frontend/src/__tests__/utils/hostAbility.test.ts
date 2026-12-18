// Copyright (c) 2024-2026 Bryan Everly
// Licensed under the GNU Affero General Public License v3.0 (AGPL-3.0).
// See the LICENSE file in the project root for the full terms.

// ROADMAP 28.16 (G1): one answer for "can this host do that?", from the
// agent's capability report (shaped as sysmanage-agent's
// core/capabilities.build_capability_report sends it) and the server's
// eligibility for plan-based features.

import { describe, expect, test } from 'vitest';
import type { TFunction } from 'i18next';
import {
    AbilityHost,
    abilityCode,
    capabilityReasonText,
    hostAbility,
} from '../../utils/hostAbility';

// English through: the default value, interpolated the way i18next does.
const t = ((key: string, def?: string, opts?: Record<string, string>) =>
    (def ?? key).replace(/\{\{(\w+)\}\}/g, (_m, name) => opts?.[name] ?? '')) as unknown as TFunction;

const report = (overrides = {}) => ({
    schema_version: 1,
    commands: ['get_system_info', 'apply_deployment_plan', 'install_packages', 'collect_diagnostics'],
    unavailable: {},
    partial: {},
    not_applicable: {},
    ...overrides,
});

describe('abilityCode', () => {
    test('a host that never reported is allowed: unknown is never refused', () => {
        expect(abilityCode({}, 'update_agent')).toEqual({ allowed: true, code: null, group: null });
        expect(abilityCode(null, 'update_agent').allowed).toBe(true);
        expect(abilityCode({ agent_capabilities: report({ commands: [] }) }, 'update_agent').allowed).toBe(true);
    });

    test('an advertised command is allowed', () => {
        expect(abilityCode({ agent_capabilities: report() }, 'install_packages').allowed).toBe(true);
    });

    test('a missing command carries its group reason', () => {
        const host = { agent_capabilities: report({ unavailable: { agent_update: 'no_handler' } }) };
        expect(abilityCode(host, 'update_agent')).toEqual({ allowed: false, code: 'no_handler', group: 'agent_update' });
    });

    test('a not-applicable group wins over unavailable', () => {
        const host = { agent_capabilities: report({ not_applicable: { ubuntu_pro: 'wrong_platform' } }) };
        expect(abilityCode(host, 'ubuntu_pro_attach').code).toBe('wrong_platform');
    });

    test('a partial group on an unprivileged agent reads not_privileged', () => {
        const host = {
            agent_capabilities: report({
                partial: { services: ['restart_service', 'service_control'] },
                privilege: { mode: 'none', root: false },
            }),
        };
        expect(abilityCode(host, 'service_control').code).toBe('not_privileged');
    });

    test('a command no group claims is still refused when not listed', () => {
        expect(abilityCode({ agent_capabilities: report() }, 'brand_new_command').code).toBe('not_advertised');
    });

    test('every command of a list must be routed', () => {
        const host = { agent_capabilities: report() };
        expect(abilityCode(host, ['install_packages', 'collect_diagnostics']).allowed).toBe(true);
        expect(abilityCode(host, ['install_packages', 'uninstall_packages']).allowed).toBe(false);
    });

    test('no report: the heartbeat flag refuses privileged commands as before', () => {
        const host: AbilityHost = { is_agent_privileged: false };
        expect(abilityCode(host, 'reboot_system').code).toBe('not_privileged');
        expect(abilityCode(host, 'collect_diagnostics').allowed).toBe(true);
    });

    test('a report with a privilege block is the whole answer', () => {
        const host: AbilityHost = {
            is_agent_privileged: false,
            agent_capabilities: report({ commands: ['reboot_system'], privilege: { mode: 'sudo', root: false } }),
        };
        expect(abilityCode(host, 'reboot_system').allowed).toBe(true);
    });

    test('a report without a privilege block still honors the heartbeat flag', () => {
        const host: AbilityHost = { is_agent_privileged: false, agent_capabilities: report({ commands: ['reboot_system'] }) };
        expect(abilityCode(host, 'reboot_system').code).toBe('not_privileged');
    });
});

describe('hostAbility', () => {
    test('the reason is translated', () => {
        const host = { agent_capabilities: report({ unavailable: { hostname: 'not_privileged' } }) };
        const ability = hostAbility(t, host, 'change_hostname');
        expect(ability.allowed).toBe(false);
        expect(ability.reason).toMatch(/no root access/);
    });

    test('server eligibility refuses a plan-based feature the agent supports', () => {
        const ability = hostAbility(t, { agent_capabilities: report() }, 'apply_deployment_plan', {
            eligibility: { eligible: false, reason: 'unsupported_platform' },
        });
        expect(ability).toEqual({
            allowed: false,
            code: 'unsupported_platform',
            reason: 'Not available on this operating system yet',
        });
    });

    test("the server's own sentence wins over the code", () => {
        const ability = hostAbility(t, {}, null, {
            eligibility: { eligible: false, reason: 'x', detail: 'Not on NetBSD' },
        });
        expect(ability.reason).toBe('Not on NetBSD');
    });

    test('eligible and advertised is allowed', () => {
        expect(hostAbility(t, { agent_capabilities: report() }, 'apply_deployment_plan', {
            eligibility: { eligible: true },
        })).toEqual({ allowed: true, code: null, reason: null });
    });
});

describe('capabilityReasonText', () => {
    test('a missing tool is named', () => {
        expect(capabilityReasonText(t, 'missing_tool', 'backup')).toBe('Requires restate, which is not installed on this host');
    });

    test.each([
        ['not_privileged', 'cannot use sudo or doas'],
        ['engine_plan', 'deployment plan'],
        ['sandboxed', 'strict snap or Flatpak'],
        ['turned_off_on_host', 'agent configuration file'],
    ])('the suppression reason %s has a label, not the raw code', (code, phrase) => {
        const text = capabilityReasonText(t, code);
        expect(text).not.toBe(code);
        expect(text).toContain(phrase);
    });

    test('an unknown code from a newer agent is shown as-is', () => {
        expect(capabilityReasonText(t, 'brand_new_reason')).toBe('brand_new_reason');
    });
});
