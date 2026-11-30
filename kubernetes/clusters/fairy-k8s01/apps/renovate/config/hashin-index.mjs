import { once } from 'node:events';
import { createServer } from 'node:http';

const maxMetadataBytes = 32 * 1024 * 1024;

function hasReleaseHashes(metadata) {
  const releases = metadata?.releases;
  return releases && typeof releases === 'object' && !Array.isArray(releases) &&
    Object.values(releases).every((files) => Array.isArray(files) && files.every((file) => {
      const digest = file?.digests?.sha256;
      return typeof digest === 'string' && /^[a-f0-9]{64}$/i.test(digest);
    }));
}

export async function startHashinIndex(pipIndex) {
  const upstream = URL.parse(pipIndex);
  if (!upstream || !['http:', 'https:'].includes(upstream.protocol) ||
    upstream.username || upstream.password || upstream.pathname !== '/pypi/simple/' ||
    upstream.search || upstream.hash) {
    throw new Error('Expected the package proxy PyPI simple index');
  }
  const server = createServer(async (request, response) => {
    const match = /^\/pypi\/([a-z0-9][a-z0-9._-]*)\/json$/i.exec(request.url);
    if (request.method !== 'GET' || !match) {
      return response.writeHead(404).end();
    }
    try {
      const reply = await fetch(new URL('/pypi' + request.url, upstream), {
        redirect: 'error', signal: AbortSignal.timeout(30_000),
      });
      if (reply.status !== 200) {
        await reply.body?.cancel();
        return response.writeHead(reply.status === 404 ? 404 : 502).end();
      }
      const chunks = [];
      let size = 0;
      for await (const chunk of reply.body) {
        size += chunk.length;
        if (size > maxMetadataBytes) throw new Error('PyPI metadata exceeds size limit');
        chunks.push(chunk);
      }
      const body = Buffer.concat(chunks, size);
      if (!hasReleaseHashes(JSON.parse(body))) throw new Error('Invalid PyPI release digests');
      console.log(JSON.stringify({ msg: 'Hashin metadata served by package proxy', package: match[1] }));
      return response.writeHead(200, { 'Content-Type': 'application/json' }).end(body);
    } catch {
      return response.writeHead(502).end();
    }
  });
  server.listen(0, '127.0.0.1');
  await once(server, 'listening');
  server.unref();
  return { url: `http://127.0.0.1:${server.address().port}`, server };
}
