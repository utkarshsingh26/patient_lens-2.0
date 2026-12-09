import { createRealtime, rawSql } from '@neon/realtime/server';

const database = decodeURIComponent(new URL(process.env.DATABASE_URL).pathname.slice(1));
const realtime = createRealtime({
  url: process.env.NEON_REALTIME_URL,
  secret: process.env.NEON_REALTIME_SECRET,
  db: database,
});

try {
  const subscription = await realtime.subscribe(rawSql(
    process.argv[2],
    [process.argv[3]],
  ), { materialize: false });

  subscription.onUpdate(() => console.log('patients'));
  await new Promise((resolve) => {
    const finish = (state) => {
      if (state.status === 'closed' || state.status === 'error') resolve();
    };
    subscription.onStateChange(finish);
    finish(subscription.getState());
  });
} finally {
  realtime.close();
}
