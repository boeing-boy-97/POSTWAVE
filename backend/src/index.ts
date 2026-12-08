import app from './app';
import { config } from './config';
import { logger } from './utils/logger';

const PORT = config.port || 3000;

app.listen(PORT, '0.0.0.0', () => {
  logger.info('🚀 Social Media Scheduler Backend API running at http://0.0.0.0:%d', PORT);
});
