import { CanActivate, ExecutionContext, Injectable, ServiceUnavailableException, UnauthorizedException } from '@nestjs/common';

@Injectable()
export class AdminGuard implements CanActivate {
  canActivate(context: ExecutionContext): boolean {
    const req = context.switchToHttp().getRequest();
    if (req.method === 'GET') return true;

    const expected = process.env.ADMIN_API_KEY ?? '';
    const production = (process.env.APP_ENV ?? 'development') === 'production';
    if (!expected) {
      if (production) throw new ServiceUnavailableException('ADMIN_API_KEY is required in production');
      return true;
    }
    const provided = req.headers['x-admin-key'];
    if (provided !== expected) throw new UnauthorizedException('Invalid admin key');
    return true;
  }
}
