// Copyright (c) 2024-2026 Bryan Everly
// Licensed under the GNU Affero General Public License v3.0 (AGPL-3.0).
// See the LICENSE file in the project root for the full terms.

import { render, screen, fireEvent, act } from '@testing-library/react';
import { vi } from 'vitest';
import MfaEmailCode, { EMAIL_CODE_COOLDOWN_MS } from '../../Components/Login/MfaEmailCode';
import { requestMfaEmailCode } from '../../Services/mfa';

vi.mock('../../Services/mfa', () => ({ requestMfaEmailCode: vi.fn() }));

const setup = async () => {
  const onFocusCode = vi.fn();
  const onExpired = vi.fn();
  await act(async () => {
    render(<MfaEmailCode pendingToken="pend-9" onFocusCode={onFocusCode} onExpired={onExpired} />);
  });
  return { onFocusCode, onExpired };
};

const action = () => screen.getByRole('button', { name: 'Email me a code instead' });

const click = async () => {
  await act(async () => {
    fireEvent.click(action());
  });
};

describe('MfaEmailCode', () => {
  beforeEach(() => {
    vi.clearAllMocks();
  });

  afterEach(() => {
    vi.useRealTimers();
  });

  test('sends the pending token and page language, confirms without the address, refocuses the code', async () => {
    vi.mocked(requestMfaEmailCode).mockResolvedValueOnce({ sent: true, message: 'm' });
    const { onFocusCode, onExpired } = await setup();
    await click();
    expect(requestMfaEmailCode).toHaveBeenCalledWith('pend-9', 'en');
    const sent = screen.getByTestId('mfa-email-sent');
    expect(sent).toHaveTextContent('We sent a code to your email address. It expires in 10 minutes.');
    expect(sent).not.toHaveTextContent('@');
    expect(onFocusCode).toHaveBeenCalled();
    expect(onExpired).not.toHaveBeenCalled();
  });

  test('is disabled for a minute after a code went out', async () => {
    vi.useFakeTimers();
    vi.mocked(requestMfaEmailCode).mockResolvedValue({ sent: true, message: 'm' });
    await setup();
    await click();
    expect(action()).toBeDisabled();
    await act(async () => {
      vi.advanceTimersByTime(EMAIL_CODE_COOLDOWN_MS - 1);
    });
    expect(action()).toBeDisabled();
    await act(async () => {
      vi.advanceTimersByTime(1);
    });
    expect(action()).toBeEnabled();
  });

  test("shows the server's reason when email is unavailable", async () => {
    vi.mocked(requestMfaEmailCode).mockRejectedValueOnce({
      response: { status: 503, data: { detail: 'The code could not be sent by email.' } },
    });
    const { onFocusCode } = await setup();
    await click();
    expect(screen.getByTestId('mfa-email-error')).toHaveTextContent('The code could not be sent by email.');
    expect(screen.queryByTestId('mfa-email-sent')).not.toBeInTheDocument();
    expect(action()).toBeEnabled();
    expect(onFocusCode).toHaveBeenCalled();
  });

  test("shows the server's reason for a rate limit", async () => {
    vi.mocked(requestMfaEmailCode).mockRejectedValueOnce({
      response: { status: 429, data: { detail: 'Wait a minute' } },
    });
    await setup();
    await click();
    expect(screen.getByTestId('mfa-email-error')).toHaveTextContent('Wait a minute');
  });

  test('an unreachable server says so', async () => {
    vi.mocked(requestMfaEmailCode).mockRejectedValueOnce(new Error('Network Error'));
    await setup();
    await click();
    expect(screen.getByTestId('mfa-email-error')).toHaveTextContent(/Cannot reach the SysManage server/);
  });

  test('a failure without a reason gets a generic message', async () => {
    vi.mocked(requestMfaEmailCode).mockRejectedValueOnce({ response: { status: 500, data: {} } });
    await setup();
    await click();
    expect(screen.getByTestId('mfa-email-error')).toHaveTextContent(
      'The code could not be sent. Try again in a minute.',
    );
  });

  test('an expired pending token hands back to the login page', async () => {
    vi.mocked(requestMfaEmailCode).mockRejectedValueOnce({ response: { status: 401 } });
    const { onExpired } = await setup();
    await click();
    expect(onExpired).toHaveBeenCalled();
    expect(screen.queryByTestId('mfa-email-error')).not.toBeInTheDocument();
  });
});
