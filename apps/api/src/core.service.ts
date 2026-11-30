import { Injectable } from '@nestjs/common';
import type { Request, Response } from 'express';

@Injectable()
export class CoreService {
  private readonly baseUrl = (process.env.CORE_URL ?? 'http://127.0.0.1:8000').replace(/\/$/, '');

  async forward(request: Request, response: Response): Promise<void> {
    const headers = new Headers();
    for (const name of ['cookie', 'content-type', 'x-csrf-token', 'origin']) {
      const value = request.headers[name];
      if (typeof value === 'string') headers.set(name, value);
    }
    const hasBody = !['GET', 'HEAD'].includes(request.method);
    try {
      const upstream = await fetch(`${this.baseUrl}${request.originalUrl}`, {
        method: request.method,
        headers,
        body: hasBody ? JSON.stringify(request.body ?? {}) : undefined,
        redirect: 'manual',
        signal: AbortSignal.timeout(120000),
      });
      for (const name of ['content-type', 'content-disposition', 'cache-control', 'x-history-has-more']) {
        const value = upstream.headers.get(name);
        if (value) response.setHeader(name, value);
      }
      const cookies = upstream.headers.getSetCookie();
      if (cookies.length) response.setHeader('set-cookie', cookies);
      response.status(upstream.status).send(Buffer.from(await upstream.arrayBuffer()));
    } catch {
      response.status(503).json({ error: 'CORE_UNAVAILABLE', detail: 'The trading core did not respond. No success is assumed.' });
    }
  }
}
