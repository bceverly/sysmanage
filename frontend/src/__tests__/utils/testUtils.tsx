// Copyright (c) 2024-2026 Bryan Everly
// Licensed under the GNU Affero General Public License v3.0 (AGPL-3.0).
// See the LICENSE file in the project root for the full terms.

import React from 'react';
import { render, RenderOptions } from '@testing-library/react';
import { BrowserRouter } from 'react-router';
import { vi } from 'vitest';

// Custom render function that includes providers
interface AllTheProvidersProps {
  children: React.ReactNode;
}

const AllTheProviders: React.FC<AllTheProvidersProps> = ({ children }) => {
  return (
    <BrowserRouter>
      {children}
    </BrowserRouter>
  );
};

const customRender = (
  ui: React.ReactElement,
  options?: Omit<RenderOptions, 'wrapper'>
) => render(ui, { wrapper: AllTheProviders, ...options });

// Export everything from testing-library
export * from '@testing-library/react';

// Override render method
export { customRender as render };

// Helper functions for common test scenarios
export const mockLocalStorage = {
  getItem: vi.fn(),
  setItem: vi.fn(),
  removeItem: vi.fn(),
  clear: vi.fn(),
};

export const setupLocalStorageMock = () => {
  Object.defineProperty(globalThis, 'localStorage', {
    value: mockLocalStorage,
    writable: true
  });
};

// An obviously fake, three-part session value for unit tests.  It is not a
// JWT and is not signed: nothing ever verifies it.
export const TEST_SESSION_VALUE = ['test-header', 'test-payload', 'test-signature'].join('.');

export const createMockApiResponse = (data: any, status = 200) => ({
  data,
  status,
  statusText: 'OK',
  headers: {},
  config: {}
});

export const waitForLoadingToFinish = () => 
  new Promise(resolve => setTimeout(resolve, 0));

// Simple test to satisfy Jest requirement
describe('Test Utils', () => {
  test('utility functions exist', () => {
    expect(mockLocalStorage).toBeDefined();
    expect(setupLocalStorageMock).toBeDefined();
    expect(TEST_SESSION_VALUE).toBeDefined();
    expect(createMockApiResponse).toBeDefined();
    expect(waitForLoadingToFinish).toBeDefined();
  });
});