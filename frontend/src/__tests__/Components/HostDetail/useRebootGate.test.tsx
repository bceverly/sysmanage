// Copyright (c) 2024-2026 Bryan Everly
// Licensed under the GNU Affero General Public License v3.0 (AGPL-3.0).
// See the LICENSE file in the project root for the full terms.

// 2026-12-18: the vulnerability tab's "Fixed on reboot" offers the host
// page's own Reboot -- with the same ability, unsafe-reboot and role gates --
// and the vulnerability page reaches it through /hosts/<id>?reboot=1.

import { renderHook } from '@testing-library/react';
import { MemoryRouter } from 'react-router';
import React from 'react';
import { beforeEach, describe, expect, test, vi } from 'vitest';

vi.mock('react-i18next', () => ({
    useTranslation: () => ({ t: (_k: string, fallback?: string) => fallback ?? _k, i18n: { language: 'en' } }),
}));

const perms = vi.hoisted(() => ({ allowed: true }));
vi.mock('../../../Services/permissions', () => ({
    hasPermissionSync: () => perms.allowed,
    SecurityRoles: { REBOOT_HOST: 'Reboot Host' },
}));

import {
    usePluginHostActions,
    useRebootFromQuery,
    useRebootGate,
} from '../../../Components/HostDetail/useRebootGate';
import type { SysManageHost } from '../../../Services/hosts';

const host = {
    id: 'h1',
    fqdn: 'beast.example',
    active: true,
    is_agent_privileged: true,
    platform: 'Linux',
    agent_capabilities: { commands: ['reboot_system'] },
} as unknown as SysManageHost;

const wrapper = (path: string) =>
    ({ children }: { children: React.ReactNode }) => <MemoryRouter initialEntries={[path]}>{children}</MemoryRouter>;

beforeEach(() => {
    perms.allowed = true;
});

describe('useRebootGate', () => {
    test('allowed for an online host whose agent can reboot', () => {
        const { result } = renderHook(() => useRebootGate(host), { wrapper: wrapper('/') });
        expect(result.current.allowed).toBe(true);
    });

    test('an unsafe reboot reads as its reason; an offline host is refused', () => {
        const unsafe = { ...host, reboot_unsafe: true, reboot_unsafe_reason: 'dpkg is half-configured' };
        const { result } = renderHook(() => useRebootGate(unsafe as SysManageHost), { wrapper: wrapper('/') });
        expect(result.current).toEqual({ allowed: false, reason: 'dpkg is half-configured' });
        const offline = renderHook(() => useRebootGate({ ...host, active: false } as SysManageHost), {
            wrapper: wrapper('/'),
        });
        expect(offline.result.current.allowed).toBe(false);
    });
});

describe('usePluginHostActions', () => {
    test("hands the page's own reboot to a plugin tab", () => {
        const onReboot = vi.fn();
        const { result } = renderHook(() => usePluginHostActions(host, onReboot), { wrapper: wrapper('/') });
        expect(result.current.reboot?.allowed).toBe(true);
        result.current.reboot?.onClick();
        expect(onReboot).toHaveBeenCalledTimes(1);
    });

    test('without the REBOOT_HOST role it is refused, with the reason', () => {
        perms.allowed = false;
        const { result } = renderHook(() => usePluginHostActions(host, vi.fn()), { wrapper: wrapper('/') });
        expect(result.current.reboot).toMatchObject({
            allowed: false,
            reason: 'You do not have the Reboot Host role.',
        });
    });

    test('nothing to hand over without a reboot handler', () => {
        const { result } = renderHook(() => usePluginHostActions(host, undefined), { wrapper: wrapper('/') });
        expect(result.current).toEqual({});
    });
});

describe('useRebootFromQuery', () => {
    test('?reboot=1 opens the confirmation once', () => {
        const onReboot = vi.fn();
        const { rerender } = renderHook(() => useRebootFromQuery(host, onReboot), {
            wrapper: wrapper('/hosts/h1?reboot=1'),
        });
        rerender();
        expect(onReboot).toHaveBeenCalledTimes(1);
    });

    test('not without the parameter, nor without the role, nor before the host loads', () => {
        const onReboot = vi.fn();
        renderHook(() => useRebootFromQuery(host, onReboot), { wrapper: wrapper('/hosts/h1') });
        renderHook(() => useRebootFromQuery(null, onReboot), { wrapper: wrapper('/hosts/h1?reboot=1') });
        perms.allowed = false;
        renderHook(() => useRebootFromQuery(host, onReboot), { wrapper: wrapper('/hosts/h1?reboot=1') });
        expect(onReboot).not.toHaveBeenCalled();
    });
});
