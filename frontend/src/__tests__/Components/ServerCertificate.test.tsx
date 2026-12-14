// Copyright (c) 2024-2026 Bryan Everly
// Licensed under the GNU Affero General Public License v3.0 (AGPL-3.0).
// See the LICENSE file in the project root for the full terms.

// The server's own TLS certificate (28.29): the banner that says a stronger
// certificate exists, and the section on the post-quantum card.

import { act, fireEvent, render, screen } from '@testing-library/react';
import { MemoryRouter } from 'react-router';
import { describe, expect, it, vi } from 'vitest';

const i18n = vi.hoisted(() => {
    const t = (_k: string, fallback?: string | object, values?: Record<string, unknown>) => {
        let text = typeof fallback === 'string' ? fallback : _k;
        for (const [name, value] of Object.entries(values ?? {})) {
            text = text.split(`{{${name}}}`).join(String(value));
        }
        return text;
    };
    return { t };
});
vi.mock('react-i18next', () => ({ useTranslation: () => i18n }));

import ServerCertificateBanner, { certificateBannerKind } from '../../Components/ServerCertificateBanner';
import ServerCertificateSection from '../../Components/ServerCertificateSection';
import { POST_QUANTUM_STATUS_EVENT } from '../../Services/postQuantum';
import type { CertificateVendor, ServerCertificateStatus } from '../../Services/postQuantum';

const vendor = (over: Partial<CertificateVendor> = {}): CertificateVendor => ({
    id: 'openbao', name: 'OpenBao PKI', status: 'available', trust: 'private',
    products: 'ML-DSA certificates', target_date: null, url: 'https://openbao.example/pq',
    last_reviewed: '2026-12-14', ...over,
});

const leaf = {
    subject: 'CN=console.lab', issuer: "CN=R11,O=Let's Encrypt", subject_cn: 'console.lab',
    issuer_cn: 'R11', issuer_org: "Let's Encrypt", signature_algorithm: 'sha256WithRSAEncryption',
    signature_family: 'classical' as const, signature_hash: 'sha256',
    key: { family: 'classical', type: 'ECDSA', bits: 256, curve: 'secp256r1' },
    not_after: '2027-03-01T00:00:00+00:00', days_left: 77, self_signed: false, weaknesses: [],
};

const cert = (over: Partial<ServerCertificateStatus> = {}): ServerCertificateStatus => ({
    report: { source: 'handshake', leaf, chain: [], strength: 'classical', acme: 'likely', weaknesses: [] },
    issuer_vendor: null,
    vendors: [vendor(), vendor({ id: 'letsencrypt', name: "Let's Encrypt", status: 'announced', trust: 'public', target_date: '2027-02-28' })],
    available: [vendor()],
    agents: { can: 3, cannot: 0, unknown: 0, blocking: [] },
    kind: 'pq_available',
    banner: true,
    vendors_reviewed: '2026-12-14',
    ...over,
});

const publish = (serverCertificate: ServerCertificateStatus | null) => act(() => {
    globalThis.dispatchEvent(new CustomEvent(POST_QUANTUM_STATUS_EVENT, {
        detail: { hosts: {}, server_certificate: serverCertificate },
    }));
});

const renderBanner = () => render(<MemoryRouter><ServerCertificateBanner /></MemoryRouter>);

describe('which certificate banner', () => {
    it('is the server\'s choice unless sysmanage.yaml hides it', () => {
        expect(certificateBannerKind(cert())).toBe('pq_available');
        expect(certificateBannerKind(cert({ kind: 'weak' }))).toBe('weak');
        expect(certificateBannerKind(cert({ banner: false }))).toBeNull();
        expect(certificateBannerKind(cert({ kind: null }))).toBeNull();
        expect(certificateBannerKind(null)).toBeNull();
    });
});

describe('ServerCertificateBanner', () => {
    it('names the vendors when every agent can validate ML-DSA', () => {
        renderBanner();
        publish(cert());
        const banner = screen.getByTestId('server-certificate-banner');
        expect(banner).toHaveAttribute('data-kind', 'pq_available');
        expect(banner).toHaveTextContent('OpenBao PKI');
        expect(banner).toHaveTextContent('sha256WithRSAEncryption');
    });

    it('says to upgrade the agents first, never to switch', () => {
        renderBanner();
        publish(cert({ kind: 'agents_first', agents: { can: 1, cannot: 2, unknown: 1, blocking: [] } }));
        const banner = screen.getByTestId('server-certificate-banner');
        expect(banner).toHaveTextContent('could not validate one yet: 3');
        expect(banner).toHaveTextContent('upgrade them first');
    });

    it('names the issuer and where to get it when the issuer offers it', () => {
        renderBanner();
        publish(cert({ kind: 'issuer_offers', issuer_vendor: vendor({ name: 'Future CA', trust: 'public', url: 'https://future.example/pq' }) }));
        const banner = screen.getByTestId('server-certificate-banner');
        expect(banner).toHaveTextContent('from Future CA is classical');
        expect(banner).toHaveTextContent('https://future.example/pq');
    });

    it('names what is below classical guidance', () => {
        renderBanner();
        publish(cert({ kind: 'weak', report: { leaf, weaknesses: [{ position: 0, code: 'rsa_small' }, { position: 0, code: 'weak_hash' }] } }));
        const banner = screen.getByTestId('server-certificate-banner');
        expect(banner).toHaveTextContent('an RSA key under 2048 bits, a SHA-1 or MD5 signature');
    });

    it('shows nothing when sysmanage.yaml hides it, or with no status', () => {
        renderBanner();
        publish(cert({ banner: false }));
        expect(screen.queryByTestId('server-certificate-banner')).toBeNull();
        publish(null);
        expect(screen.queryByTestId('server-certificate-banner')).toBeNull();
    });
});

describe('ServerCertificateSection', () => {
    it('describes the leaf, the agents and the vendor list', () => {
        render(<ServerCertificateSection status={cert()} canChange saving={false} onRefresh={() => undefined} />);
        expect(screen.getByTestId('server-certificate-algorithms')).toHaveTextContent('Key: ECDSA secp256r1');
        expect(screen.getByTestId('server-certificate-pq')).toHaveTextContent('Post-quantum: no (classical)');
        expect(screen.getByTestId('server-certificate-agents')).toHaveTextContent('can validate an ML-DSA certificate: 3');
        expect(screen.getByTestId('server-certificate-vendors')).toHaveTextContent('announced, target 2027-02-28');
    });

    it('lists the agents that would be cut off', () => {
        const blocking = [{ id: 'h1', fqdn: 'old.lab', capability: 'cannot' as const, tls_library: 'OpenSSL 3.0.13' }];
        render(<ServerCertificateSection status={cert({ agents: { can: 0, cannot: 1, unknown: 0, blocking } })}
            canChange saving={false} onRefresh={() => undefined} />);
        expect(screen.getByTestId('server-certificate-blocking')).toHaveTextContent('old.lab');
        expect(screen.getByTestId('server-certificate-blocking')).toHaveTextContent('OpenSSL 3.0.13');
    });

    it('says why nothing was read, and lets an administrator check again', () => {
        const onRefresh = vi.fn();
        render(<ServerCertificateSection status={cert({ report: { error: 'handshake_failed' }, kind: null })}
            canChange saving={false} onRefresh={onRefresh} />);
        expect(screen.getByTestId('server-certificate-missing')).toHaveTextContent('The TLS handshake to this server failed');
        fireEvent.click(screen.getByTestId('server-certificate-refresh'));
        expect(onRefresh).toHaveBeenCalledTimes(1);
    });

    it('says the banner is hidden by sysmanage.yaml, and only an administrator checks again', () => {
        render(<ServerCertificateSection status={cert({ banner: false })} canChange={false} saving={false} onRefresh={() => undefined} />);
        expect(screen.getByText(/hidden by security.server_certificate_banner: false/)).toBeInTheDocument();
        expect(screen.getByTestId('server-certificate-refresh')).toBeDisabled();
    });
});
