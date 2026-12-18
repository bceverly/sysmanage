// Copyright (c) 2024-2026 Bryan Everly
// Licensed under the GNU Affero General Public License v3.0 (AGPL-3.0).
// See the LICENSE file in the project root for the full terms.

// Post-quantum key exchange (28.18): the banner during the move, and the
// setting that refuses classical connections without locking anyone out.

import { act, render, screen, waitFor, fireEvent } from '@testing-library/react';
import { MemoryRouter } from 'react-router';
import { beforeEach, describe, expect, it, vi } from 'vitest';

const i18n = vi.hoisted(() => {
    // One stable t, as react-i18next gives: a new one per render reloads the card.
    const t = (_k: string, fallback?: string | object, values?: Record<string, unknown>) => {
        let text = typeof fallback === 'string' ? fallback : _k;
        for (const [name, value] of Object.entries(values ?? {})) {
            text = text.replace(`{{${name}}}`, String(value));
        }
        return text;
    };
    return { t };
});
vi.mock('react-i18next', () => ({ useTranslation: () => i18n }));

const service = vi.hoisted(() => ({ get: vi.fn(), require: vi.fn(), allow: vi.fn(), clearRefused: vi.fn() }));
vi.mock('../../Services/postQuantum', async (importOriginal) => ({
    ...(await importOriginal<typeof import('../../Services/postQuantum')>()),
    postQuantumService: service,
}));

import PostQuantumBanner, { bannerKind } from '../../Components/PostQuantumBanner';
import PostQuantumCard from '../../Components/PostQuantumCard';
import { POST_QUANTUM_STATUS_EVENT } from '../../Services/postQuantum';
import type { PostQuantumStatus } from '../../Services/postQuantum';

const status = (over: Partial<PostQuantumStatus> = {}, hosts: Partial<PostQuantumStatus['hosts']> = {}): PostQuantumStatus => ({
    required: false,
    hosts: { post_quantum: 3, classical: 0, unknown: 0, not_ready: [], ...hosts },
    server_tls_library: 'OpenSSL 3.5.5',
    server_capable: true,
    left_out: [],
    can_change: true,
    ...over,
});

describe('which banner', () => {
    it('points at requiring the channel once everything is post-quantum and classical is refused (2026-12-13)', () => {
        const offered = { offered: true, required: false, key_sha256: null };
        const all = { channel_authenticated: 3, channel_none: 0, channel_unknown: 0, restate_classical: 0 };
        expect(bannerKind(status({ required: true, channel: offered }, all))).toBe('channelReady');
        // Not yet: a host without the channel, a classical restate, the channel
        // not offered or already required, refusal off, no rights, or the yaml.
        expect(bannerKind(status({ required: true, channel: offered }, { ...all, channel_authenticated: 2, channel_none: 1 }))).toBeNull();
        expect(bannerKind(status({ required: true, channel: offered }, { ...all, restate_classical: 1 }))).toBeNull();
        expect(bannerKind(status({ required: true, channel: { ...offered, offered: false } }, all))).toBeNull();
        expect(bannerKind(status({ required: true, channel: { ...offered, required: true } }, all))).toBeNull();
        expect(bannerKind(status({ required: true, channel: offered, can_change: false }, all))).toBeNull();
        expect(bannerKind(status({ required: true, channel: offered, banner: false }, all))).toBeNull();
        expect(bannerKind(status({ channel: offered }, all))).toBe('ready');
    });

    it('counts the upgrade lane once the channel is required, whatever the yaml says', () => {
        const channel = { offered: true, required: true, key_sha256: null };
        expect(bannerKind(status({ channel }, { channel_none: 2 }))).toBe('lane');
        expect(bannerKind(status({ channel, banner: false }, { channel_none: 1 }))).toBe('lane');
        expect(bannerKind(status({ channel, required: true }, { channel_none: 1 }))).toBe('lane');
        expect(bannerKind(status({ channel, required: true, refused: [{ verified: true, host_id: 'h1', count: 1 } as never] }, { channel_none: 1 }))).toBe('refused');
        expect(bannerKind(status({ channel: { ...channel, required: false } }, { channel_none: 2 }))).toBe('ready');
    });
    it('warns while hosts are classical or silent', () => {
        expect(bannerKind(status({}, { classical: 1 }))).toBe('classical');
        expect(bannerKind(status({}, { unknown: 2 }))).toBe('classical');
    });
    it('says all is well, to someone who can act on it', () => {
        expect(bannerKind(status())).toBe('ready');
        expect(bannerKind(status({ can_change: false }))).toBeNull();
    });
    it('names a server that cannot do it first', () => {
        expect(bannerKind(status({ server_capable: false }, { classical: 2 }))).toBe('server');
    });
    it('stays quiet on a FIPS server, which cannot be anything but classical', () => {
        expect(bannerKind(status({ server_fips: true }, { classical: 3 }))).toBeNull();
    });
    it('nags again on a FIPS server whose sysmanage.yaml allows post-quantum', () => {
        expect(bannerKind(status({ server_fips: true, server_fips_override: true }, { classical: 3 }))).toBe('classical');
    });
    it('does not ask to upgrade FIPS hosts, nor call the fleet ready with them', () => {
        expect(bannerKind(status({}, { classical: 2, fips: 2 }))).toBeNull();
        expect(bannerKind(status({}, { classical: 3, fips: 2 }))).toBe('classical');
    });
    it('hides the migration banner only when sysmanage.yaml says so', () => {
        expect(bannerKind(status({ banner: false }, { classical: 1 }))).toBeNull();
        expect(bannerKind(status({ banner: false }))).toBeNull();
        expect(bannerKind(status({ banner: true }, { classical: 1 }))).toBe('classical');
    });
    it('shows an error once refused agents tried to connect, whatever sysmanage.yaml says', () => {
        const refused = [{ verified: true, host_id: 'h1', name: 'laptop', count: 2 }];
        expect(bannerKind(status({ required: true, refused }))).toBe('refused');
        expect(bannerKind(status({ required: true, refused, banner: false }))).toBe('refused');
        expect(bannerKind(status({ required: true, refused: [] }))).toBeNull();
    });

    it('raises no alarm for clients that never proved an agent identity (a scanner, 2026-12-18)', () => {
        const refused = [{ verified: false, address: '185.12.59.118', count: 2 }];
        expect(bannerKind(status({ required: true, refused }))).toBeNull();
    });
    it('says nothing once required, or with no hosts', () => {
        expect(bannerKind(status({ required: true }, { classical: 1 }))).toBeNull();
        expect(bannerKind(status({}, { post_quantum: 0 }))).toBeNull();
        expect(bannerKind(null)).toBeNull();
    });
});

describe('PostQuantumBanner', () => {
    beforeEach(() => {
        localStorage.setItem('bearer_token', 'x');
        service.get.mockReset();
    });

    it('counts the hosts that need upgrading, and the ones already post-quantum', async () => {
        // The post-quantum count is shown too: without it, "Classical: 0" read
        // as "none are post-quantum" (Bryan, production, 2026-12-11).
        service.get.mockResolvedValue({ status: status({}, { post_quantum: 3, classical: 2, unknown: 1 }), browserGroup: null });
        render(<MemoryRouter><PostQuantumBanner /></MemoryRouter>);
        const banner = await screen.findByTestId('post-quantum-banner');
        expect(banner).toHaveTextContent('Post-quantum: 3. Classical: 2. Not reporting (their agents are too old to say): 1.');
        expect(banner).toHaveTextContent('Show hosts');
    });

    it('turns to "everything looks good" with the way to the setting', async () => {
        service.get.mockResolvedValue({ status: status(), browserGroup: null });
        render(<MemoryRouter><PostQuantumBanner /></MemoryRouter>);
        const banner = await screen.findByTestId('post-quantum-banner');
        expect(banner.getAttribute('data-kind')).toBe('ready');
        expect(banner).toHaveTextContent('Refuse classical connections');
    });

    it('goes at once when the list is cleared on the settings card, not at its next check (2026-12-13)', async () => {
        const refused = [{ verified: true, host_id: 'h1', name: 'laptop', count: 1 }];
        service.get.mockResolvedValue({ status: status({ required: true, refused }), browserGroup: null });
        render(<MemoryRouter><PostQuantumBanner /></MemoryRouter>);
        expect((await screen.findByTestId('post-quantum-banner')).getAttribute('data-kind')).toBe('refused');
        act(() => {
            globalThis.dispatchEvent(new CustomEvent(POST_QUANTUM_STATUS_EVENT, {
                detail: status({ required: true, refused: [] }, { post_quantum: 0, classical: 0, unknown: 0 }),
            }));
        });
        expect(screen.queryByTestId('post-quantum-banner')).toBeNull();
    });
});

describe('PostQuantumCard', () => {
    beforeEach(() => {
        service.get.mockReset();
        service.require.mockReset();
    });

    it('will not take the change from a classical browser', async () => {
        service.get.mockResolvedValue({ status: status(), browserGroup: 'X25519' });
        render(<PostQuantumCard />);
        expect(await screen.findByTestId('post-quantum-browser')).toHaveTextContent('classical (X25519)');
        expect(screen.getByTestId('post-quantum-require')).toBeDisabled();
    });

    it('not before a host has connected post-quantum', async () => {
        service.get.mockResolvedValue({ status: status({}, { post_quantum: 0, classical: 1 }), browserGroup: 'X25519MLKEM768' });
        render(<PostQuantumCard />);
        expect(await screen.findByTestId('post-quantum-require')).toBeDisabled();
    });

    it('asks for confirmation while hosts are not ready', async () => {
        service.get.mockResolvedValue({ status: status({}, { classical: 1 }), browserGroup: 'X25519MLKEM768' });
        service.require.mockRejectedValueOnce({
            response: { status: 409, data: { detail: { code: 'hosts_not_ready', message: '1 host(s) still connect...' } } },
        });
        service.require.mockResolvedValueOnce({ status: status({ required: true }), browserGroup: 'X25519MLKEM768' });
        render(<PostQuantumCard />);
        fireEvent.click(await screen.findByTestId('post-quantum-require'));
        fireEvent.click(await screen.findByText('Refuse them anyway'));
        await waitFor(() => expect(service.require).toHaveBeenLastCalledWith(true));
        await waitFor(() => expect(screen.getByTestId('post-quantum-state')).toHaveTextContent('Classical connections are refused.'));
    });

    it('lists hosts whose restate a proxy requiring post-quantum would refuse', async () => {
        service.get.mockResolvedValue({
            status: status({}, {
                restate_classical: 2,
                restate_not_ready: [
                    { id: 'a', fqdn: 'old.lab', restate_version: '5.2.0.3' },
                    { id: 'b', fqdn: 'quiet.lab', restate_version: null },
                ],
            }),
            browserGroup: 'X25519MLKEM768',
        });
        render(<PostQuantumCard />);
        const list = await screen.findByTestId('post-quantum-restate');
        expect(list).toHaveTextContent('older than 5.3.0.3');
        expect(list).toHaveTextContent('old.lab');
        expect(list).toHaveTextContent('restate 5.2.0.3');
        expect(list).toHaveTextContent('restate version not reported');
    });

    it('shows no restate list when every client is ready', async () => {
        service.get.mockResolvedValue({ status: status(), browserGroup: 'X25519MLKEM768' });
        render(<PostQuantumCard />);
        await screen.findByTestId('post-quantum-require');
        expect(screen.queryByTestId('post-quantum-restate')).toBeNull();
    });

    it('says a FIPS server stays classical, and will not offer the switch', async () => {
        service.get.mockResolvedValue({ status: status({ server_fips: true }), browserGroup: 'X25519MLKEM768' });
        render(<PostQuantumCard />);
        expect(await screen.findByTestId('post-quantum-fips')).toHaveTextContent('FIPS mode');
        expect(screen.getByTestId('post-quantum-require')).toBeDisabled();
    });

    it('says how to allow it anyway on a FIPS server', async () => {
        service.get.mockResolvedValue({ status: status({ server_fips: true }), browserGroup: 'X25519MLKEM768' });
        render(<PostQuantumCard />);
        expect(await screen.findByTestId('post-quantum-fips')).toHaveTextContent('security.post_quantum_in_fips');
    });

    it('warns, and offers the switch, on a FIPS server with the override', async () => {
        service.get.mockResolvedValue({
            status: status({ server_fips: true, server_fips_override: true }),
            browserGroup: 'X25519MLKEM768',
        });
        render(<PostQuantumCard />);
        expect(await screen.findByTestId('post-quantum-fips-override')).toHaveTextContent('outside the FIPS boundary');
        expect(screen.queryByTestId('post-quantum-fips')).toBeNull();
        expect(screen.getByTestId('post-quantum-require')).not.toBeDisabled();
    });

    it('labels FIPS hosts among those not yet post-quantum', async () => {
        service.get.mockResolvedValue({
            status: status({}, {
                classical: 1,
                fips: 1,
                not_ready: [{ id: '1', fqdn: 'fips.lab', tls_status: 'classical', fips: true }],
            }),
            browserGroup: 'X25519MLKEM768',
        });
        render(<PostQuantumCard />);
        expect(await screen.findByTestId('post-quantum-fips-hosts')).toHaveTextContent('Hosts in FIPS mode: 1');
        expect(screen.getByTestId('post-quantum-hosts')).toHaveTextContent('FIPS mode');
    });

    it('lists the hosts left out once refused', async () => {
        service.get.mockResolvedValue({
            status: status({ required: true, left_out: [{ id: '1', fqdn: 'old.lab', tls_status: 'classical', tls_group: 'X25519' }] }),
            browserGroup: 'X25519MLKEM768',
        });
        render(<PostQuantumCard />);
        expect(await screen.findByTestId('post-quantum-hosts')).toHaveTextContent('old.lab');
    });

    it('lists refused classical connections, known and unknown, with a way to clear them', async () => {
        const refused = [
            { verified: true, host_id: 'h1', name: 'laptop.lab', address: '10.0.0.5', last_seen: '2026-12-10T12:00:00+00:00', count: 3 },
            { verified: false, name: 'who.example', address: '203.0.113.9', last_seen: '2026-12-10T12:00:00+00:00', count: 1 },
        ];
        service.get.mockResolvedValue({ status: status({ required: true, refused }), browserGroup: 'X25519MLKEM768' });
        service.clearRefused.mockResolvedValue({ status: status({ required: true, refused: [] }), browserGroup: 'X25519MLKEM768' });
        render(<PostQuantumCard />);
        const agents = await screen.findByTestId('post-quantum-refused-agents');
        expect(agents).toHaveTextContent('laptop.lab');
        expect(agents).toHaveTextContent('known host');
        expect(agents).toHaveTextContent('attempts: 3');
        expect(agents).not.toHaveTextContent('who.example');
        const others = screen.getByTestId('post-quantum-refused-unidentified');
        expect(others).toHaveTextContent('Unidentified clients refused');
        expect(others).toHaveTextContent('who.example');
        expect(others).toHaveTextContent('not a verified host');
        fireEvent.click(screen.getByText('Clear both lists'));
        await waitFor(() => expect(screen.queryByTestId('post-quantum-refused')).toBeNull());
        expect(service.clearRefused).toHaveBeenCalled();
    });

    it('offers no clear button to someone who cannot change the setting', async () => {
        const refused = [{ verified: false, name: 'x', count: 1 }];
        service.get.mockResolvedValue({ status: status({ required: true, refused, can_change: false }), browserGroup: null });
        render(<PostQuantumCard />);
        await screen.findByTestId('post-quantum-refused');
        expect(screen.queryByText('Clear the list')).toBeNull();
    });

    it('shows only scanners calmly, with no red panel (2026-12-18)', async () => {
        const refused = [{ verified: false, address: '185.12.59.118', count: 2 }];
        service.get.mockResolvedValue({ status: status({ required: true, refused }), browserGroup: null });
        render(<PostQuantumCard />);
        const others = await screen.findByTestId('post-quantum-refused-unidentified');
        expect(others).toHaveTextContent('185.12.59.118');
        expect(screen.queryByTestId('post-quantum-refused-agents')).toBeNull();
        expect(screen.getByText('Clear the list')).toBeTruthy();
    });
});
