import { Router, Request, Response, NextFunction } from 'express';
import { requireAuth } from '../../middleware/auth';
import { prisma } from '../../config/database';
import { toAccountDTO } from '../../dto';
import { logger } from '../../utils/logger';

const router = Router();
router.use(requireAuth);

// GET /api/accounts - List user's connected social accounts (strictly serialized via DTO)
router.get('/', async (req: Request, res: Response, next: NextFunction) => {
  try {
    const userId = req.user!.id;
    const accounts = await prisma.account.findMany({
      where: { userId },
      orderBy: { connectedAt: 'desc' },
    });

    res.json({
      success: true,
      count: accounts.length,
      data: accounts.map(toAccountDTO),
    });
  } catch (error) {
    next(error);
  }
});

// POST /api/accounts/connect - Manual connection is disabled.
// Accounts must be connected through the platform's official OAuth flow, which
// returns a verified platform account ID and an encrypted token. Accepting a
// pasted token or generating an identifier here would create fake connections.
router.post('/connect', async (req: Request, res: Response) => {
  res.status(400).json({
    success: false,
    code: 'MANUAL_CONNECTION_DISABLED',
    error: 'Manual account connection is disabled. Connect this account through its official OAuth flow.',
  });
});

// DELETE /api/accounts/:id - Disconnect account
router.delete('/:id', async (req: Request, res: Response, next: NextFunction) => {
  try {
    const userId = req.user!.id;
    const id = String(req.params.id);

    const account = await prisma.account.findFirst({
      where: { id, userId },
    });

    if (!account) {
      return res.status(404).json({ success: false, error: 'Social account not found or access denied.' });
    }

    await prisma.account.delete({
      where: { id },
    });

    logger.info('Account %s disconnected by user %s', id, userId);
    res.json({ success: true, message: 'Account disconnected successfully.', id });
  } catch (error) {
    next(error);
  }
});

export default router;
