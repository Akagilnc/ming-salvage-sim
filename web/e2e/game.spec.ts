import { expect, test } from '@playwright/test';
import type { Snapshot } from '../src/types';

test('opening court', async ({ page }, info) => {
  const errors: string[] = [];
  page.on('pageerror', error => errors.push(error.message));
  page.on('console', msg => { if (msg.type() === 'error') errors.push(msg.text()); });
  page.on('requestfailed', req => {
    const reason = req.failure()?.errorText;
    // Chromium reports a body abort even after a successful no-content action.
    if (reason === 'net::ERR_ABORTED' && req.url().endsWith('/actions') && req.existingResponse()?.status() === 204) return;
    errors.push(req.url() + ' ' + reason);
  });
  page.on('response', res => { if (res.status() >= 400) errors.push(res.status() + ' ' + res.url()); });
  const shot = (name: string) => page.screenshot({ fullPage: true, path: info.outputPath(name + '.png') });
  const button = (name: string) => page.getByRole('button', { name, exact: true });

  await page.goto(process.env.GAME_URL!);
  await expect(button('新开一局')).toBeVisible();
  await shot('title');
  await button('新开一局').click();
  await expect(page.locator('.hud2-nav')).toHaveText(['菜单', '召对', '名册']);
  await expect(page.locator('.hud2-year')).toHaveText([/大明/, /太仓.*\d/, /内库.*\d/]);
  const map = page.locator('.map-terrain-image');
  await expect(map).toBeInViewport();
  for (const plaque of await page.locator('.hud2-nav, .hud2-year').all()) await expect(plaque).toBeInViewport();
  await map.evaluate((img: HTMLImageElement) => img.decode());
  await page.locator('.hud2-bg').evaluate(async room => {
    const texture = getComputedStyle(room).backgroundImage;
    for (const patch of ['::before', '::after']) {
      const style = getComputedStyle(room, patch);
      if (style.content === 'none' || style.backgroundImage !== texture) throw Error(patch + ' missing room texture');
    }
    const image = new Image();
    image.src = texture.slice(5, -2);
    await image.decode();
  });
  await shot('hall');

  const state: Snapshot = await (await page.request.get(process.env.GAME_URL + '/state')).json();
  const papers = state.game!.desk.matters.flatMap(m => m.petitions);
  expect(papers.length).toBeGreaterThan(1);
  await page.getByRole('button', { name: /^奏疏：/ }).first().click();
  const list = page.getByRole('article', { name: '奏疏列表' });
  const bar = page.locator('footer').filter({ has: button('过月') });
  await expect(bar).toHaveText('召对过月');
  for (const fraction of [0, 0.5, 1]) {
    const bottom = await list.evaluate((el, f) => {
      if (el.scrollHeight <= el.clientHeight) throw Error('Expected a scrolling petition list');
      el.scrollTop = (el.scrollHeight - el.clientHeight) * f;
      return el.getBoundingClientRect().bottom;
    }, fraction);
    expect(bottom).toBeLessThanOrEqual((await bar.boundingBox())!.y);
  }
  const groups = list.locator('.decision-options');
  await expect(groups).toHaveCount(papers.length);
  for (const [i, paper] of papers.entries()) {
    await groups.nth(i).evaluate(el => el.scrollIntoView({ block: 'center' }));
    const options = groups.nth(i).locator('.decision-option');
    await expect(options).toHaveCount(paper.options.length);
    for (const [j, { title }] of paper.options.entries()) {
      const option = options.nth(j);
      await expect(option).toContainText(title);
      await option.click({ trial: true });
      await expect(option).toBeInViewport({ ratio: 0.99 });
    }
    await shot('paper-' + i);
  }

  const first = groups.first().locator('.decision-option').first();
  await first.click();
  await groups.nth(1).locator('.decision-option').first().click();
  await first.evaluate(el => el.scrollIntoView({ block: 'center' }));
  await expect(first).toHaveAttribute('aria-pressed', 'true');
  await shot('draft');
  await groups.first().getByRole('button', { name: '落朱批' }).click();
  await expect(list.getByText(/^已批：/)).toBeVisible();
  await expect(groups).toHaveCount(papers.length - 1);
  for (const group of await groups.all()) await group.locator('.decision-option').first().click({ trial: true });
  await list.getByText(/^已批：/).evaluate(el => el.scrollIntoView({ block: 'center' }));
  await expect(groups.first().getByRole('button', { name: '落朱批' })).toBeEnabled();
  await shot('remaining');

  for (const cancel of ['再看看', 'Escape']) {
    await bar.getByRole('button', { name: '过月' }).click();
    const confirmation = page.getByText('尚有 ' + (papers.length - 1) + ' 件未批，过月后按留中处理。确认过月？');
    await expect(confirmation).toBeVisible();
    await shot('confirm-' + cancel);
    if (cancel === 'Escape') await page.keyboard.press(cancel);
    else await button(cancel).click();
    await expect(confirmation).toBeHidden();
    await expect(list).toBeVisible();
    await shot('cancel-' + cancel);
  }
  await button('关闭弹窗').click();
  await page.getByRole('button', { name: /^名册：/ }).click();
  await page.getByPlaceholder('搜索姓名/职位…').fill('王承恩');
  await page.getByRole('button', { name: /王承恩/ }).click();
  await expect(page.locator('.roster-details')).toContainText('所在');
  await shot('roster');
  await page.keyboard.press('Escape');
  await button('游戏菜单').click();
  await button('回主菜单').click();
  await expect(button('新开一局')).toBeVisible();
  expect(errors).toEqual([]);
});
