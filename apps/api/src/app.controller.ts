import { All, Controller, Req, Res } from '@nestjs/common';
import type { Request, Response } from 'express';
import { CoreService } from './core.service';

@Controller()
export class AppController {
  constructor(private readonly core: CoreService) {}

  @All('*path')
  async proxy(@Req() request: Request, @Res() response: Response) {
    await this.core.forward(request, response);
  }
}
