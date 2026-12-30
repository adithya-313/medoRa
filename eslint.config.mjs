// @ts-check

import eslint from '@eslint/js';
import tseslint from 'typescript-eslint';

export default tseslint.config({
  // Built files, not written by hand.
  ignores: ['desktop/target/**', 'desktop/ui/**', 'desktop/ui-demo/**', 'owner/ui/**', 'owner/ui-demo/**', 'bench/**'],
}, {
  files: ['desktop/**/*.ts', 'desktop/**/*.tsx', 'owner/**/*.ts', 'owner/**/*.tsx', 'admin/**/*.ts'],
  extends: [
    eslint.configs.recommended,
    tseslint.configs.strict,
  ],
});
