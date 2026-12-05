export class ApiError extends Error {
  constructor(message: string, public status: number) {
    super(message);
    this.name = 'ApiError';
  }
}

export async function requestApi(path: string, body?: unknown, csrf = '', signal?: AbortSignal) {
  const longAction = body !== undefined && !['/auth/login', '/auth/logout'].includes(path);
  const timeout = AbortSignal.timeout(longAction ? 120000 : 20000);
  try {
    const response = await fetch(`/api${path}`, {
      method: body === undefined ? 'GET' : 'POST',
      headers: body === undefined ? {} : { 'Content-Type': 'application/json', 'X-CSRF-Token': csrf },
      body: body === undefined ? undefined : JSON.stringify(body),
      credentials: 'same-origin',
      cache: 'no-store',
      signal: signal ? AbortSignal.any([signal, timeout]) : timeout,
    });
    const text = await response.text();
    let payload;
    try { payload = JSON.parse(text); }
    catch { throw new ApiError(response.status >= 500 ? 'The trading backend is unavailable. Please retry shortly.' : 'The backend returned an unreadable response. Please retry.', response.status); }
    if (!response.ok) {
      const code = payload.error ?? payload.detail;
      const message = code === 'ORIGIN_REJECTED'
        ? 'Sign in at https://algo-trading-by-aarif.vercel.app. The cloud backend does not accept login from this address.'
        : response.status >= 500
          ? 'The trading backend is unavailable. Please retry shortly.'
          : typeof code === 'string' ? code : `Request failed (${response.status}).`;
      throw new ApiError(message, response.status);
    }
    return payload;
  } catch (error) {
    if (signal?.aborted) throw error;
    if (timeout.aborted) throw new ApiError(longAction ? 'The request timed out. Refresh the records before retrying this action.' : 'The trading backend did not respond within 20 seconds. Check the AWS server and retry.', 0);
    if (error instanceof ApiError) throw error;
    throw new ApiError('Cannot reach the trading backend. Check your connection and retry.', 0);
  }
}
