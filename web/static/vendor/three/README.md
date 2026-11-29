# three.js r160（随平台分发）

控制中心舞台皮肤（`/assets/skins/control-center/`）用的三维引擎，只在本人选用控制中心时才下载。

- 来源：npm `three@0.160.0`，`build/three.module.min.js`、`examples/jsm/renderers/CSS3DRenderer.js`、`examples/jsm/geometries/RoundedBoxGeometry.js`。
- 改动：两个扩展里的 `from 'three'` 改成相对路径 `./three.module.min.js`，免得页面需要 import map。别的没动。
- 许可：MIT，见同目录 `LICENSE`。
- 升级：换同一版本的这三个文件，重做上面的路径替换，再跑 `tests/web/test_stage_skins.py`。
