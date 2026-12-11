// Copyright (c) 2024-2026 Bryan Everly
// Licensed under the GNU Affero General Public License v3.0 (AGPL-3.0).
// See the LICENSE file in the project root for the full terms.

// The post-quantum agent channel card (28.23): the key agents pin, which
// hosts use the channel, and the switch that refuses agents without it.

import { render, screen, waitFor, fireEvent } from '@testing-library/react';
import { beforeEach, describe, expect, it, vi } from 'vitest';

const i18n = vi.hoisted(() => {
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

const service = vi.hoisted(() => ({
    get: vi.fn(), requireChannel: vi.fn(), allowWithoutChannel: vi.fn(), updateAgent: vi.fn(),
}));
vi.mock('../../Services/postQuantum', async (importOriginal) => ({
    ...(await importOriginal<typeof import('../../Services/postQuantum')>()),
    postQuantumService: service,
}));

import PostQuantumChannelCard from '../../Components/PostQuantumChannelCard';
import type { PostQuantumStatus } from '../../Services/postQuantum';

const KEY = 'a12c26d92cee45d9e2c69b7573523f0eb3446b7c8f340116b83835ef495301a5';

const status = (
    channel: Partial<NonNullable<PostQuantumStatus['channel']>> = {},
    hosts: Partial<PostQuantumStatus['hosts']> = {},
    over: Partial<PostQuantumStatus> = {},
): PostQuantumStatus => ({
    required: false,
    hosts: {
        post_quantum: 3, classical: 0, unknown: 0, not_ready: [],
        channel_authenticated: 2, channel_none: 0, channel_unknown: 0, channel_not_ready: [],
        ...hosts,
    },
    left_out: [],
    can_change: true,
    channel: { offered: true, required: false, key_sha256: KEY, ...channel },
    ...over,
});

const view = (s: PostQuantumStatus) => ({ status: s, browserGroup: null });

describe('PostQuantumChannelCard', () => {
    beforeEach(() => {
        service.get.mockReset();
        service.requireChannel.mockReset();
        service.allowWithoutChannel.mockReset();
    });

    it('shows the key agents pin, so an operator can compare it', async () => {
        service.get.mockResolvedValue(view(status()));
        render(<PostQuantumChannelCard />);
        expect(await screen.findByTestId('post-quantum-channel-key')).toHaveTextContent(KEY);
        expect(screen.getByText(/with the channel 2/)).toBeInTheDocument();
    });

    it('says when the server cannot run it, and offers no switch', async () => {
        service.get.mockResolvedValue(view(status({ offered: false, key_sha256: null })));
        render(<PostQuantumChannelCard />);
        expect(await screen.findByTestId('post-quantum-channel-unavailable')).toBeInTheDocument();
        expect(screen.getByTestId('post-quantum-channel-require')).toBeDisabled();
    });

    it('lists hosts without the channel and asks before requiring it', async () => {
        service.get.mockResolvedValue(view(status({}, {
            channel_none: 1,
            channel_not_ready: [{ id: 'h1', fqdn: 'old.lab', tls_status: 'post_quantum', pq_channel: 'none' }],
        })));
        service.requireChannel
            .mockRejectedValueOnce({ response: { data: { detail: { code: 'hosts_not_ready', message: '1 host(s) do not connect' } } } })
            .mockResolvedValueOnce(view(status({ required: true })));
        render(<PostQuantumChannelCard />);
        expect(await screen.findByText('old.lab')).toBeInTheDocument();
        fireEvent.click(screen.getByTestId('post-quantum-channel-require'));
        expect(await screen.findByText('1 host(s) do not connect')).toBeInTheDocument();
        fireEvent.click(screen.getByText('Require it anyway'));
        await waitFor(() => expect(service.requireChannel).toHaveBeenLastCalledWith(true));
        expect(await screen.findByTestId('post-quantum-channel-state'))
            .toHaveTextContent('An agent without it is sent only the agent update');
    });

    it('once required, lists the upgrade lane and sends its agents the update', async () => {
        const lane = [
            { id: 'h1', fqdn: 'old.lab', tls_status: 'post_quantum' as const, pq_channel: 'none' as const },
            { id: 'h2', fqdn: 'older.lab', tls_status: 'classical' as const, pq_channel: 'none' as const },
        ];
        service.get.mockResolvedValue(view(status({ required: true }, {
            channel_none: 2, channel_not_ready: lane,
        })));
        service.updateAgent.mockImplementation(async (id: string) => {
            if (id === 'h2') throw new Error('403');
        });
        render(<PostQuantumChannelCard />);
        expect(await screen.findByTestId('post-quantum-channel-lane')).toBeInTheDocument();
        expect(screen.getAllByText('upgrade only: receives nothing but the agent update')).toHaveLength(2);
        fireEvent.click(screen.getByTestId('post-quantum-channel-update-all'));
        await waitFor(() => expect(service.updateAgent).toHaveBeenCalledTimes(2));
        expect(await screen.findByText(/Update sent/)).toBeInTheDocument();
        expect(screen.getByText(/Could not send the update/)).toBeInTheDocument();
    });

    it('shows no lane while the channel is optional', async () => {
        service.get.mockResolvedValue(view(status({}, {
            channel_none: 1,
            channel_not_ready: [{ id: 'h1', fqdn: 'old.lab', tls_status: 'post_quantum', pq_channel: 'none' }],
        })));
        render(<PostQuantumChannelCard />);
        expect(await screen.findByText('old.lab')).toBeInTheDocument();
        expect(screen.queryByTestId('post-quantum-channel-lane')).not.toBeInTheDocument();
    });

    it('lets an administrator accept agents without it again', async () => {
        service.get.mockResolvedValue(view(status({ required: true })));
        service.allowWithoutChannel.mockResolvedValue(view(status()));
        render(<PostQuantumChannelCard />);
        fireEvent.click(await screen.findByText('Accept agents without the channel'));
        await waitFor(() => expect(service.allowWithoutChannel).toHaveBeenCalled());
    });

    it('is read-only for others', async () => {
        service.get.mockResolvedValue(view(status({}, {}, { can_change: false })));
        render(<PostQuantumChannelCard />);
        expect(await screen.findByText('Only an administrator can change this setting.')).toBeInTheDocument();
        expect(screen.getByTestId('post-quantum-channel-require')).toBeDisabled();
    });
});
