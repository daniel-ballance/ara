import { describe, expect, it } from 'vitest';
import { extractDeepLinkFromArgv, parseAraDeepLink } from '../src/main/deeplink';

describe('ara:// deep link parser & security allowlist', () => {
  it('parses valid module, record, and environment deep links', () => {
    expect(parseAraDeepLink('ara://module/fleet-ops')).toEqual({
      env: null,
      moduleId: 'fleet-ops',
      recordId: null,
    });
    expect(parseAraDeepLink('ara://module/fleet-ops/record/42')).toEqual({
      env: null,
      moduleId: 'fleet-ops',
      recordId: '42',
    });
    expect(parseAraDeepLink('ara://env/lab/module/fleet-ops/record/nyc-rt-01')).toEqual({
      env: 'lab',
      moduleId: 'fleet-ops',
      recordId: 'nyc-rt-01',
    });
    expect(parseAraDeepLink('ara://env/prod/module/site-ops-brief')).toEqual({
      env: 'prod',
      moduleId: 'site-ops-brief',
      recordId: null,
    });
  });

  it('rejects non-navigation actions, path traversal, credentials, and unknown schemes', () => {
    expect(parseAraDeepLink('https://example.com/module/fleet-ops')).toBeNull();
    expect(parseAraDeepLink('ara://action/delete-all')).toBeNull();
    expect(parseAraDeepLink('ara://module/fleet-ops/confirm/token123')).toBeNull();
    expect(parseAraDeepLink('ara://module/../../etc/passwd')).toBeNull();
    expect(parseAraDeepLink('ara://user:pass@module/fleet-ops')).toBeNull();
    expect(parseAraDeepLink('ara://module/')).toBeNull();
  });

  it('extracts valid deep link from argv while skipping unrelated flags', () => {
    expect(
      extractDeepLinkFromArgv(['/usr/bin/ara-app', '--ozone-platform=headless', 'ara://module/fleet-ops/record/3']),
    ).toEqual({
      env: null,
      moduleId: 'fleet-ops',
      recordId: '3',
    });
    expect(extractDeepLinkFromArgv(['/usr/bin/ara-app', 'ara://action/evil'])).toBeNull();
  });
});
