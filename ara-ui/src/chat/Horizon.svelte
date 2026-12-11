<script lang="ts">
  const id = $props.id();
</script>

<svg viewBox="0 0 760 160" preserveAspectRatio="xMaxYMid slice" aria-hidden="true">
  <defs>
    <linearGradient id="{id}-sky" x2="0" y2="1">
      <stop stop-color="#262957" />
      <stop offset=".36" stop-color="#665fa9" />
      <stop offset=".64" stop-color="#eb93a1" />
      <stop offset=".78" stop-color="#ffcf90" />
      <stop offset="1" stop-color="#686ab1" />
    </linearGradient>
    <radialGradient id="{id}-glow">
      <stop stop-color="#ffdf93" stop-opacity=".95" />
      <stop offset="1" stop-color="#ff9996" stop-opacity="0" />
    </radialGradient>
    <path id="{id}-fir" d="M0 0l-3 10 1 -1 -4 8 3 -1 -6 10 4 -1 -6 10h22l-6 -10 4 1 -6 -10 3 1 -4 -8 1 1Z" />
  </defs>
  <path fill="url(#{id}-sky)" d="M0 0h760v160H0z" />
  <ellipse fill="url(#{id}-glow)" cx="623" cy="99" rx="151" ry="97" />
  <circle cx="623" cy="83" r="21" fill="#fff5cd" />
  <g fill="#fffbef">
    {#each Array(54) as _, i}
      <circle cx={317 + i * 109 % 440} cy={6 + i * i * 7 % 61} r={i % 4 ? .6 : 1} opacity={i % 3 ? .55 : .94} />
    {/each}
    <path d="M550 28l1 5 5 1 -5 1 -1 5 -1 -5 -5 -1 5 -1zM697 17l.7 3.3 3.3.7 -3.3.7 -.7 3.3 -.7 -3.3 -3.3 -.7 3.3 -.7z"/>
    <path d="M459 85l86 -3 23 3zm168 -9 44 -3 18 3zm-83 16 71 -2 -20 2z" opacity=".48"/>
  </g>
  <path fill="#84619a" d="M300 128l117 -43 38 11 59 -18 29 18 27 -9 41 23 27 -10 29 -15 24 7 69 -42v78z"/>
  <path fill="#504d8a" d="M247 128l164 -53 35 18 26 -7 55 21 34 -5 47 19 31 -9 35 -17 17 -1 69 -35v69z"/>
  <path fill="#333969" d="M160 125l208 -62 44 17 55 29 48 5 70 11zm476 0 70 -33 54 -15v48z"/>
  <path stroke="#ffdda8" stroke-linecap="round" opacity=".85" d="M607 126h34m-25 3h17m-24 2h15m-8 4h12m-6 4h10m-21 4h14m-4 4h5"/>
  <path fill="#20264c" d="M0 88l380 -13 70 33 73 16 52 6 -129 5 145 21 19 4H0zM760 96l-41 4 -41 14 -41 5 -6 5 55 2 -33 6 107 4z"/>
  <g fill="#131a35">
    <path d="M0 78l392 23 98 38 94 21H0zm760 26 -28 16 -16 20 -29 10 -43 10h116z"/>
    {#each Array(43) as _, i}
      {@const scale = (.26 + (i * 19 % 17) / 17) * (1 - i / 49)}
      <use href="#{id}-fir" transform="translate({367 + i * 5} {99 + i * 1.52 - 32 * scale}) scale({scale})"/>
    {/each}
    {#each Array(22) as _, i}
      {@const scale = (.42 + (i * 7 % 11) / 11) * (1 - i / 23)}
      <use href="#{id}-fir" transform="translate({760 - i * 4} {107 + i * 2.8 - 32 * scale}) scale({scale})"/>
    {/each}
  </g>
</svg>

<style>
  svg { position: absolute; inset: 0; width: 100%; height: 100%; }
</style>
