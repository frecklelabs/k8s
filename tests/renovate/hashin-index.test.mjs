import assert from 'node:assert/strict';
import { once } from 'node:events';
import { createServer } from 'node:http';
import test from 'node:test';
import { startHashinIndex } from '../../kubernetes/clusters/fairy-k8s01/apps/renovate/config/hashin-index.mjs';

test('Hashin can only use canonical package JSON from the pip proxy', async (context) => {
  const requests = [];
  const hash = 'a'.repeat(64);
  const metadata = { releases: { '1.0.0': [{ digests: { sha256: hash } }] } };
  const backend = createServer((request, response) => {
    requests.push(request.url);
    switch (request.url) {
      case '/pypi/pypi/example/json':
        return response.end(JSON.stringify(metadata));
      case '/pypi/pypi/hidden/json':
        return response.end(JSON.stringify({ releases: {} }));
      case '/pypi/pypi/redirect/json':
        return response.writeHead(302, { Location: '/pypi/pypi/example/json' }).end();
      case '/pypi/pypi/no-digest/json':
        return response.end(JSON.stringify({ releases: { '1.0.0': [{}] } }));
      default:
        return response.writeHead(404).end();
    }
  });
  backend.listen(0, '127.0.0.1');
  await once(backend, 'listening');
  context.after(() => backend.close());
  const pipIndex = `http://127.0.0.1:${backend.address().port}/pypi/simple/`;
  const adapter = await startHashinIndex(pipIndex);
  context.after(() => adapter.server.close());
  assert.equal(adapter.server.address().address, '127.0.0.1');
  const get = (path, options) => fetch(adapter.url + path, options);
  assert.deepEqual(await (await get('/pypi/example/json')).json(), metadata);
  assert.deepEqual(await (await get('/pypi/hidden/json')).json(), { releases: {} });
  assert.equal((await get('/pypi/missing/json')).status, 404);
  assert.equal((await get('/pypi/redirect/json')).status, 502);
  assert.equal((await get('/pypi/no-digest/json')).status, 502);
  assert.equal((await get('/pypi/example/json?bad=1')).status, 404);
  assert.equal((await get('/pypi/example/json', { method: 'POST' })).status, 404);
  assert.equal((await get('/pypi/simple/example/')).status, 404);
  assert.deepEqual(requests, ['example', 'hidden', 'missing', 'redirect', 'no-digest'].map((name) => `/pypi/pypi/${name}/json`));
  await assert.rejects(startHashinIndex(new URL('/wrong/', pipIndex).href), /Expected the package proxy/);
});
