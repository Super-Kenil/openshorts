import { defineConfig } from 'wxt';

export default defineConfig({
  manifest: {
    name: 'OpenShorts Capture',
    description: 'Records the YouTube live you are watching, at the quality the player plays, into your OpenShorts folder.',
    permissions: ['storage', 'tabs'],
    host_permissions: ['http://127.0.0.1/*', 'http://localhost/*'],
  },
});
