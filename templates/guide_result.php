<?php /** @var array $res @var array $answers */ ?>
<div class="guide-head">
  <div><h1><?= t('Søren foreslår') ?></h1><p><?= h(theme_name($res['theme'])) ?>. <a href="/guide"><?= t('Ta guiden på nytt') ?></a></p>
    <p><a class="btn small ghost" href="#" data-open-soren data-ask="<?= h(t('Hvorfor passer disse forslagene for meg, og hva er forskjellen på dem?')) ?>"><span data-soren="leaf"></span> <?= t('Spør Søren om forslagene') ?></a></p></div>
</div>

<div class="picks">
  <?php foreach ($res['picks'] as $i => $c): ?>
    <article class="pick<?= $i === 0 ? ' best' : '' ?>">
      <?php if ($i === 0): ?><span class="badge"><?= t('Beste treff') ?></span><?php endif ?>
      <a href="/produkt/<?= h($c['slug']) ?>" class="card-img"><?php if ($c['img']): ?><img src="/<?= h($c['img']) ?>" alt=""><?php endif ?></a>
      <a href="/produkt/<?= h($c['slug']) ?>" class="card-name"><?= h($c['name']) ?></a>
      <p class="price"><?= kr((int) $c['price_ore']) ?></p>
      <ul class="reasons"><?php foreach ($c['why'] ?: [t('Populær i denne kategorien')] as $w): ?><li><?= h($w) ?></li><?php endforeach ?></ul>
      <form method="post" action="/handlekurv/legg-til"><?= csrf_field() ?><input type="hidden" name="product" value="<?= (int) $c['id'] ?>"><input type="hidden" name="via" value="guide"><input type="hidden" name="back" value="<?= h($_SERVER['REQUEST_URI']) ?>"><button class="btn small"><?= t('Legg i kurv') ?></button></form>
    </article>
  <?php endforeach ?>
</div>

<?php
// Find or build (PRODUCTINTELLIGENCE connection 1): the same product IDs go to the comparison or into the theme's Byggelab
$pickIds = array_map(fn($c) => (int) $c['id'], $res['picks']);
$labIds = array_slice(array_values(array_unique([...$pickIds, ...array_map(fn($c) => (int) $c['id'], $res['bundle'])])), 0, 8);
?>
<section class="guide-next" aria-labelledby="gn-h">
  <h2 id="gn-h"><?= t('Vil du bare sammenligne disse produktene, eller bygge et komplett oppsett?') ?></h2>
  <div class="ga-row">
    <a class="btn small ghost" href="/sammenlign?ids=<?= h(implode(',', array_slice($pickIds, 0, 4))) ?>"><?= t('Sammenlign forslagene') ?></a>
    <?php if (isset(Byggelab::BUILDERS[$res['theme']])): ?>
      <a class="btn small" href="/byggelab/<?= h($res['theme']) ?>?c=<?= h(implode(',', array_map(fn($id) => "$id:1", $labIds))) ?>"><?= t('Bygg oppsettet i Byggelab') ?></a>
    <?php endif ?>
  </div>
  <p class="muted small"><?= t('Byggelab åpner med forslagene lagt inn, og sjekker hva som passer sammen.') ?></p>
</section>

<?php
$hidden = implode('', array_map(fn($k, $v) => '<input type="hidden" name="a[' . h($k) . ']" value="' . h($v) . '">', array_keys($answers), $answers));
?>
<section class="guide-ask" aria-labelledby="ga-h">
  <h2 id="ga-h"><?= t('Fant du det du lette etter?') ?></h2>
  <p class="muted small"><?= t('Svaret ditt gjør guiden bedre for neste kunde med lignende svar.') ?></p>
  <div class="ga-row">
    <?php foreach ($res['picks'] as $c): ?>
      <form method="post" action="/guide/svar"><?= csrf_field() . $hidden ?><input type="hidden" name="product" value="<?= (int) $c['id'] ?>">
        <button class="btn small ghost"><?= icon('check') ?><?= t('Ja: {name}', ['name' => h(mb_strimwidth($c['name'], 0, 38, '…'))]) ?></button></form>
    <?php endforeach ?>
  </div>
  <form method="post" action="/guide/svar" class="ga-no" data-none="<?= h(t('Ingen produkter funnet. Prøv et annet ord.')) ?>"><?= csrf_field() . $hidden ?>
    <input type="hidden" name="product" value="">
    <label for="ga-q"><?= t('Nei, jeg lette etter:') ?></label>
    <div class="ga-pick">
      <input id="ga-q" required maxlength="120" autocomplete="off" role="combobox" aria-autocomplete="list" aria-expanded="false" aria-controls="ga-list"
        placeholder="<?= h(t('Søk og velg et produkt fra listen')) ?>">
      <div class="suggest" id="ga-list" role="listbox" hidden></div>
    </div>
    <button class="btn small" disabled><?= t('Send') ?></button>
  </form>
</section>

<?php if ($res['bundle']): ?>
  <h2><?= t('Dette passer sammen med {name}', ['name' => h($res['picks'][0]['name'])]) ?></h2>
  <div class="grid"><?php foreach ($res['bundle'] as $c) { $via = 'guide'; require __DIR__ . '/_card.php'; } ?></div>
<?php endif ?>

<details class="trace" open>
  <summary><?= t('Slik ble forslagene valgt') ?></summary>
  <p class="muted small"><?= t('Rangeringen bruker ikke språkmodellen. Da er den rask, lik hver gang og kan ikke finne på produkter. Vil du ha det forklart med ord, trykk «Spør Søren om forslagene».') ?></p>
  <ol><?php foreach ($res['trace'] as $t): ?><li><?= h($t) ?></li><?php endforeach ?></ol>
</details>
