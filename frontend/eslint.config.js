// Copyright (c) 2024-2026 Bryan Everly
// Licensed under the GNU Affero General Public License v3.0 (AGPL-3.0).
// See the LICENSE file in the project root for the full terms.

import js from '@eslint/js';
import typescript from '@typescript-eslint/eslint-plugin';
import typescriptParser from '@typescript-eslint/parser';
import { createRequire } from 'node:module';
import react from 'eslint-plugin-react';
import reactHooks from 'eslint-plugin-react-hooks';
import security from 'eslint-plugin-security';
import i18next from 'eslint-plugin-i18next';
import sonarjs from 'eslint-plugin-sonarjs';

// eslint-plugin-react's version 'detect' calls context.getFilename(), which
// ESLint 10 removed ("contextOrFilename.getFilename is not a function"), so
// the installed React version is read here instead.
const reactVersion = createRequire(import.meta.url)('react/package.json').version;

export default [
  {
    // Top-level ignores -- applies to every block below.  Without this,
    // ``js.configs.recommended`` falls back to scanning vendored
    // ``dist/`` bundles where browser globals aren't declared, flooding
    // the report with thousands of false-positive ``no-undef``s.
    ignores: [
      'dist/**',
      'node_modules/**',
      'coverage/**',
      'plugin-dist/**',
      'public/locales/**',
      '*.config.js',
      'vite.config.ts',
      'vitest.config.ts',
      'playwright.config.ts',
    ],
  },
  js.configs.recommended,
  {
    files: ['src/**/*.{js,jsx,ts,tsx}'],
    ignores: ['src/**/*.test.{js,jsx,ts,tsx}', 'src/__tests__/**/*'],
    linterOptions: {
      // Disable reporting of unused disable directives - some are for security lint config
      reportUnusedDisableDirectives: 'off'
    },
    languageOptions: {
      parser: typescriptParser,
      ecmaVersion: 2022,
      sourceType: 'module',
      parserOptions: {
        ecmaFeatures: {
          jsx: true
        },
        // Type information, for the promise rules below (tsconfig includes
        // src with allowJs, so .js files are covered too).
        projectService: true,
        tsconfigRootDir: import.meta.dirname
      },
      globals: {
        window: 'readonly',
        document: 'readonly',
        console: 'readonly',
        process: 'readonly',
        localStorage: 'readonly',
        // Storage: the interface type of localStorage/sessionStorage, referenced
        // as a type annotation by the in-memory polyfill in setupTests.ts.
        Storage: 'readonly',
        alert: 'readonly',
        setTimeout: 'readonly',
        clearTimeout: 'readonly',
        setInterval: 'readonly',
        clearInterval: 'readonly',
        // DOM element types -- needed by useRef<HTML*Element> generics
        HTMLElement: 'readonly',
        HTMLInputElement: 'readonly',
        HTMLFormElement: 'readonly',
        HTMLImageElement: 'readonly',
        HTMLDivElement: 'readonly',
        HTMLButtonElement: 'readonly',
        HTMLAnchorElement: 'readonly',
        HTMLSpanElement: 'readonly',
        HTMLLabelElement: 'readonly',
        // DOM event types -- ``Event`` deliberately omitted; HostDetail.tsx
        // and a few other files declare their own ``Event`` interface for
        // domain-specific payloads, and adding it here would cause
        // ``no-redeclare`` errors.
        MouseEvent: 'readonly',
        KeyboardEvent: 'readonly',
        FocusEvent: 'readonly',
        Node: 'readonly',
        EventTarget: 'readonly',
        // Browser APIs used directly without import
        FormData: 'readonly',
        AbortController: 'readonly',
        Blob: 'readonly',
        URL: 'readonly',
        URLSearchParams: 'readonly',
        ResizeObserver: 'readonly',
        MutationObserver: 'readonly',
        IntersectionObserver: 'readonly',
        fetch: 'readonly'
      }
    },
    plugins: {
      '@typescript-eslint': typescript,
      'react': react,
      'react-hooks': reactHooks,
      'security': security,
      'i18next': i18next,
      'sonarjs': sonarjs
    },
    rules: {
      ...typescript.configs.recommended.rules,
      ...react.configs.recommended.rules,
      // React Hooks rules - explicitly defined since spreading config doesn't work in flat config
      'react-hooks/rules-of-hooks': 'error',
      'react-hooks/exhaustive-deps': 'warn',
      'react/react-in-jsx-scope': 'off',
      'react/prop-types': 'off',
      'react/no-unescaped-entities': 'off',
      // Maintainability limit: 1000 total lines per file (uniform across all
      // SysManage repos; matches the pylint max-module-lines / make lint gate).
      'max-lines': ['error', { max: 1000, skipBlankLines: false, skipComments: false }],
      // Cognitive-complexity cap (matches SonarQube's threshold) so over-complex
      // functions surface in `make lint` rather than a later SonarQube scan.
      'sonarjs/cognitive-complexity': ['error', 15],
      '@typescript-eslint/no-unused-vars': ['error', { 'argsIgnorePattern': '^_' }],
      '@typescript-eslint/no-explicit-any': 'warn',
      '@typescript-eslint/ban-ts-comment': 'warn',
      '@typescript-eslint/no-wrapper-object-types': 'off',
      // A promise nobody awaits or catches fails silently: the rejection
      // becomes an "unhandled rejection" in the console and the UI shows
      // nothing.  Await it, .catch() it, or mark a deliberate fire-and-forget
      // with `void`.  (SonarQube S9383; 263 findings when this landed,
      // 2026-10-01.)
      '@typescript-eslint/no-floating-promises': 'error',
      // Security plugin rule - disabled by default, but plugin needed for eslint-disable comments
      'security/detect-possible-timing-attacks': 'off',
      // i18n guard: flag hardcoded user-facing text in JSX so it can't ship
      // un-externalized.  jsx-text-only = literal text directly inside JSX
      // elements (the common case), without the false positives of logic/value
      // string literals.  Intentional non-translatable text (brand names, etc.)
      // gets a `// eslint-disable-next-line i18next/no-literal-string`.
      'i18next/no-literal-string': ['error', { mode: 'jsx-text-only' }]
    },
    settings: {
      react: {
        version: reactVersion
      }
    }
  },
  {
    // An explicit extension pattern for __tests__: ESLint does not treat a
    // catch-all like `src/__tests__/**/*` as making a file lintable, so the
    // helpers there (setup.ts...) were silently never linted.
    files: ['src/**/*.test.{js,jsx,ts,tsx}', 'src/__tests__/**/*.{js,jsx,ts,tsx}'],
    languageOptions: {
      parser: typescriptParser,
      // Type information for no-floating-promises (SonarQube scans tests too).
      parserOptions: {
        projectService: true,
        tsconfigRootDir: import.meta.dirname
      },
      globals: {
        vi: 'readonly',
        describe: 'readonly',
        test: 'readonly',
        it: 'readonly',
        expect: 'readonly',
        beforeEach: 'readonly',
        afterEach: 'readonly',
        beforeAll: 'readonly',
        afterAll: 'readonly',
        jest: 'readonly',
        window: 'readonly',
        document: 'readonly',
        localStorage: 'readonly',
        HTMLInputElement: 'readonly',
        HTMLButtonElement: 'readonly',
        Event: 'readonly',
        File: 'readonly',
        URLSearchParams: 'readonly',
        setTimeout: 'readonly',
        URL: 'readonly'
      }
    },
    plugins: {
      '@typescript-eslint': typescript,
      'react': react
    },
    rules: {
      '@typescript-eslint/no-explicit-any': 'off',
      '@typescript-eslint/no-unused-vars': 'off',
      // The TS-aware rule is off above, which leaves the BASE no-unused-vars
      // active -- and that one cannot tell a real parameter from a name in a
      // TYPE annotation, so `(cb: (v: string) => void)` reads as an unused
      // `v`. Same `^_` convention as the main block above.
      'no-unused-vars': ['error', { argsIgnorePattern: '^_' }],
      '@typescript-eslint/no-floating-promises': 'error',
      'react/prop-types': 'off'
    }
  }
];