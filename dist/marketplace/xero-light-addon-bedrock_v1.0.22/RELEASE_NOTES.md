# Release Notes — Xero-Light-Addon-bedrock v1.0.22

- **Timestamp (UTC):** 2026-12-13T23:17:24.311423+00:00
- **Git Commit SHA:** `2b5914e9c617742a0dfdea93de556c2ae71a0ee2`
- **Release Stamp `.mcaddon` SHA-256:** `86f7e7af29ed47758a002de562d70b29075b6ae514bb59ef09602ce835f2f5e3`
- **Battery Gate Fingerprint:** `061cf7be2bf6e1ba8a57b9ee98eeaa3067b67fd57c226cccb7a287ce1a5a5ff7`

## Feature Summary
- Custom Blocks: 32
- Entities: 0
- Items: 14
- Custom Recipes: 14
- Min Engine Version: [1, 21, 90]

## Git Log
- 2b5914e feat: 38 4-map vanilla PBR block sets (wet cave puddles, metals, polished stone, ice, ore glints) + shimmering reflective water, release 1.0.22
- 4ca71a4 fix: Nether dimension id minecraft:nether, around-player Y scan, continuous hell-storm particles, crimson Nether fog bound in biomes_client.json and client biomes, warm bounce lighting, seamless lava_still, release 1.0.21
- 752855d feat: Nether hellscape lava crust/vein PBR, crimson volumetric fog, bounce lighting, dense ember/flame hotspot scanner, release 1.0.20
- 88ee0a0 feat: molten lava PBR, heat-shimmer and volcanic particles (embers, bubbles, geysers, ash, rain steam, radiant heat), release 1.0.19
- 139beb5 fix: initialize every custom Molang variable in leaf particles (particle_initialization), pass a complete MolangVariableMap on every leaf spawnParticle, validator guardrail, release 1.0.18
- a51415d feat: 6-stage tilted-plane 3D leaf piles with rotations, canopy-edge shedding, water-floating leaves, weather wind, trunk-clustered drifts with spill, fall cushion, retinted oak and birch, release 1.0.17
- c86d327 feat: falling leaves and crunchable leaf piles for all 10 tree families (particles, 4-layer zero-collision pile blocks, canopy sampler, footstep crunch), release 1.0.16
- 5f2c93b fix: flashlight 13.5 block range, hit.face adjacent placement, floor-biased open cavern light, 6.5 block mid bridge, 0.35 deadzone and place-before-clear, release 1.0.15
- 9f6a051 fix: flashlight accepts cave_air with a 3x3x3 fallback scan and 24-block range, zero-emissive muted-lens icon, release 1.0.14
- ee82797 fix: flashlight glare, particle trail and corner glitches: lens emissive 16, no near node (4.5 block clearance), no beam particles, 1.75 block pullback with air-neighbour cell choice, single steady target light, release 1.0.13
