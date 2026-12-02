# 测试服务器部署（Google Cloud）

适用：在 Google Cloud 上开一台给早期用户用的海外测试服务器。设计见[自托管与部署设计稿](../superpowers/specs/2026-11-30-v1-l02-selfhost-deploy.md)第 5.3 节。

> **本篇的命令尚未在真实项目上执行。** 脚本只用假 `gcloud`、假 `docker` 做过调用顺序与幂等的自动测试（`tests/deploy/test_gcp_scripts.py`），没有连过真实的 Google Cloud。需要一个有 GCP 凭据的人按本篇做一遍，把每段下面的「实际输出」补上，并把发现的偏差改回脚本。验收项「`provision.sh` 连跑两次不报错、不重复建资源；用前一晚备份在新虚拟机上恢复」在补完之前不算通过。

## 组成

| 项 | 内容 |
| --- | --- |
| 计算 | 一台 `e2-standard-2`，Debian 12，区域缺省 `asia-east1`、可用区 `<区域>-b`；boot 盘 50GB 持久盘，删机器时保留 |
| 栈 | `docker/compose.yml`（平台、`postgres:16-bookworm`、迁移任务）叠上 `deploy/gcp/files/compose.gcp.yml`（加 Caddy 自动签 TLS，配置从宿主 `/run/xuanpu/config.json` 挂入） |
| 密钥 | Secret Manager 五个：`xuanpu-master-key`、`xuanpu-root-key-hash`、`xuanpu-google-client`、`xuanpu-feishu-app`、`xuanpu-smtp`；开机由 `xuanpu-config.service` 渲染进 tmpfs |
| 入口 | 只开 80、443（虚拟机在专用网络 `xuanpu-net`）；SSH 只经 IAP（来源固定 `35.235.240.0/20`），OS Login |
| 备份 | 每晚 03:30，`pg_dump` 加数据目录打包，传到 `gs://<项目>-xuanpu-backup/<虚拟机名>/<日期>/<时刻>Z/`（UTC）；桶 30 天保留期（期内谁都删不掉、改不了）加 30 天生命周期删除，虚拟机只能往桶里写新对象与读，不能删 |
| 健康 | 可用性检查每 5 分钟打 `https://<域名>/healthz`，失败发邮件 |
| 第一版 | 配置里开着 `v1.enabled`，核心存储 `v1.core.backend: postgres`，按[部署与运维](operations.md#v1core)的「两个角色」：运行时角色 `xuanpu_app`（`NOSUPERUSER NOBYPASSRLS`，`postgres_dsn` 用它），迁移角色就是 Compose 的超级用户 `xuanpu`（`postgres_migrate_dsn` 与旧控制面都用它）。不开 `v1.test_auth` |

## 两个数据库角色

主人隔离靠行级安全，只有运行时角色不是超级用户、没有 `BYPASSRLS` 时才起作用（不满足时平台以 `RoleSetupError` 拒绝启动）。所以测试服务器的数据库有两个角色：

| 角色 | 口令文件（虚拟机上，0600） | 怎么来 |
| --- | --- | --- |
| `xuanpu`（超级用户，迁移角色） | `/opt/xuanpu/docker/secrets/postgres_password` | Compose 的 `POSTGRES_USER`，首次起数据库时建 |
| `xuanpu_app`（运行时角色） | `/etc/xuanpu/app_db_password` | 口令由 `startup.sh`（开机）或 `install_units.sh`（部署）在不存在时生成；角色由 `deploy/gcp/files/ensure_app_role.sh` 建 |

`ensure_app_role.sh` 每次部署都跑，在数据库健康之后、迁移之前：角色不存在才建（`DO` 块里查 `pg_roles`），然后把 `LOGIN NOSUPERUSER NOBYPASSRLS` 与口令对齐，`GRANT USAGE ON SCHEMA public`，再照运维手册设 `ALTER DEFAULT PRIVILEGES FOR ROLE xuanpu`（表的增删改查、序列、函数的执行），之后迁移建的表自动授权给 `xuanpu_app`。口令经标准输入交给 `psql`，不进命令行参数。连跑两次的效果在本机 Postgres 16 上验证过：第二次不报错，角色属性 `rolsuper=f`、`rolbypassrls=f`，`xuanpu` 新建的表 `xuanpu_app` 能读写。

恢复演练时，新机器先 `deploy.sh`（建好自己的 `xuanpu_app` 与默认权限），`pg_restore` 以 `xuanpu` 身份建表，默认权限照样生效；角色是整个数据库集群的，不在 `pg_dump` 里，口令用新机器自己的。

**第一版开着时，平台启动前会检查各线声明的端口都有实现，缺了就拒绝启动。** 在各线合并之前部署，平台容器会以缺端口报错退出；这台机器是给第一版用的，不再回到只跑旧功能的配置。

虚拟机上的布局：`/opt/xuanpu/docker/`（Compose 项目、`.env`、`secrets/`、`volumes/`）、`/opt/xuanpu/gcp/`（备份与恢复脚本、单元文件）。

## 前提

- 本机装好 `gcloud`，并装上 alpha 与 beta 组件（脚本用到 `gcloud alpha monitoring policies` 与 `gcloud beta monitoring channels`）：`gcloud components install alpha beta`。已 `gcloud auth login`，当前账号能在目标项目里建这些资源，并且能用 IAP 与 OS Login 登录虚拟机（`roles/compute.osAdminLogin`、`roles/iap.tunnelResourceAccessor`）。
- 一个域名，能自己加 A 记录。
- 平台镜像已推到虚拟机能拉取的仓库（本篇不建仓库；私有仓库要给虚拟机的服务账号读权限，或在虚拟机上先 `docker login`）。
- 云平台审计日志：管理活动日志默认开启；`provision.sh` 还会为 IAP、OS Login、Secret Manager、Compute 打开数据访问日志（管理读、数据读、数据写），做法是取下项目 IAM 策略、合并 `auditConfigs`、有变化才写回，所以需要 `resourcemanager.projects.setIamPolicy` 权限；运维登录由 OS Login 与 IAP 记录。

## 1. 开通

```bash
export GCP_PROJECT=<项目 ID>
export XUANPU_DOMAIN=<测试服务器域名>
export ALERT_EMAIL=<告警邮箱>
# 可选：export GCP_REGION=asia-east1  GCP_ZONE=asia-east1-b
deploy/gcp/provision.sh
```

缺任一必填变量，脚本以退出码 2 退出。`XUANPU_VM_NAME`（缺省 `xuanpu-test`）可以改虚拟机名，用于恢复演练。`deploy.sh` 认 `XUANPU_BACKUP=off`（缺省 on），关掉这台机器的每晚备份。备份桶的 30 天生命周期与 30 天保留策略每次运行都会重设（`gcloud storage buckets update --retention-period=30d`，幂等；保留期满时生命周期的删除正好生效，两者不冲突）。可以重复执行：已存在的资源跳过，只会重做授权绑定。脚本建出：专用网络 `xuanpu-net` 与子网（自定义模式；不用 `default` 网络，因为它自带对 0.0.0.0/0 开放 22、3389 与 icmp 的规则，会让「SSH 只经 IAP」落空）、服务账号 `xuanpu-vm`（只在五个密钥上有 `secretAccessor`、在备份桶上有 `objectCreator`（备份只建对象）与 `objectViewer`（恢复要读、要列），没有能删对象的 `objectAdmin`：被攻破的虚拟机清不掉备份）、备份桶、五个空密钥、静态 IP、两条防火墙规则、虚拟机、邮件通道、可用性检查与告警策略。结尾打印静态 IP。

实际输出（待补）：

```
（待补）
```

接着把域名的 A 记录指向静态 IP，再往五个密钥里各写一个版本：

```bash
# 主密钥：32 字节随机数的 base64；根凭据摘要：根凭据的 SHA-256 十六进制
openssl rand -base64 32 | gcloud secrets versions add xuanpu-master-key --data-file=- --project="$GCP_PROJECT"
printf '%s' "<根凭据的 sha256>" | gcloud secrets versions add xuanpu-root-key-hash --data-file=- --project="$GCP_PROJECT"
# 另外三个是 JSON 对象，整体并入 config.json 顶层（不得覆盖 data_dir、master_keys 等核心字段）；没有就先留空，对应连接不启用
gcloud secrets versions add xuanpu-google-client --data-file=google-client.json --project="$GCP_PROJECT"
```

主密钥与根凭据摘要必填，缺了配置渲染失败；一个密钥如果只有被禁用的版本，当作读取失败（配置渲染失败），不当作「没设置」；其余三个没有版本时渲染日志会写明跳过。密钥的值不要放进命令行参数。

实际输出（待补）：

```
（待补）
```

## 2. 部署

```bash
export XUANPU_IMAGE=<镜像仓库，不含 tag>
deploy/gcp/deploy.sh <版本>
```

脚本把 `compose.yml`、`deploy/gcp/`、`deploy/legal/`（若存在）打包，经 IAP 上传，先等虚拟机的启动脚本写下 `/opt/xuanpu/.startup-done`（最多 10 分钟），再在虚拟机上：落位文件与 `.env`、装并加载平台容器的 AppArmor 配置（见下）、启用单元、重渲染配置（`systemctl restart xuanpu-config.service`，只重渲染配置，不动 docker 服务；配置变了才 `docker compose restart platform`）、`docker compose pull`、`docker compose up -d --wait postgres`（等数据库健康）、`ensure_app_role.sh`（第一版的运行时角色，见上）、`docker compose run --rm migrate`、`docker compose up -d`。迁移失败时不会换容器。首次部署还会在虚拟机上启用 `xuanpu-config.service` 与备份定时器。

**AppArmor 配置。** `docker/compose.yml` 给平台与迁移容器指定 `apparmor:xuanpu-platform`；叠加文件不改这一项。Debian 12 是 AppArmor 3.0，认不出仓库里给 Ubuntu 24.04 写的那份（`abi <abi/4.0>`、`userns,`、`flags=(unconfined)` 都是 AppArmor 4 的写法），所以测试服务器用 `deploy/gcp/files/xuanpu-platform.debian.apparmor`：同名、逐类放开（含 `mount`、`umount`、`pivot_root`），没有 `deny`。`install_units.sh` 在起容器之前把它装到 `/etc/apparmor.d/xuanpu-platform` 并 `apparmor_parser -r`（可重复执行；加载失败部署就失败，不退回 Docker 的 `docker-default`，那份配置拦 `mount`，bubblewrap 沙盒起不来）；开机时 `apparmor.service` 从 `/etc/apparmor.d` 先于 Docker 加载它。`apparmor` 与 `apparmor-utils` 由 `startup.sh` 装。部署后在仓库根目录核对（探针从本机经 IAP 送进容器）：

```bash
gcloud compute ssh "${XUANPU_VM_NAME:-xuanpu-test}" --tunnel-through-iap --zone=<可用区> \
  --command='cd /opt/xuanpu/docker && sudo docker inspect -f "{{.AppArmorProfile}}" $(sudo docker compose ps -q platform)'
gcloud compute ssh "${XUANPU_VM_NAME:-xuanpu-test}" --tunnel-through-iap --zone=<可用区> \
  --command='cd /opt/xuanpu/docker && sudo docker compose exec -T platform python -' < docker/sandbox_probe.py
```

第一条应打出 `xuanpu-platform`；第二条应打出 `sandbox-isolated`（探针真跑一段脚本：能写工作区、读不到平台配置与对象目录、网络只有 loopback）。第二条失败说明沙盒在这台机器上起不来，不要上线。

实际输出（待补）：

```
（待补）
```

## 3. 健康检查

```bash
curl -fsS "https://${XUANPU_DOMAIN}/healthz"
gcloud monitoring uptime list-configs --project="$GCP_PROJECT"
```

可用性检查连续失败会向 `ALERT_EMAIL` 发邮件。在虚拟机上看栈：`gcloud compute ssh "${XUANPU_VM_NAME:-xuanpu-test}" --tunnel-through-iap --zone=<可用区> --command='cd /opt/xuanpu/docker && sudo docker compose ps'`。

实际输出（待补）：

```
（待补）
```

## 4. 备份

`xuanpu-backup.timer` 每天 03:30 触发 `xuanpu-backup.service`，调用 `backup.sh`：`pg_dump -Fc` 与数据目录打包，传到 `gs://<项目>-xuanpu-backup/<虚拟机名>/<YYYY-MM-DD>/<HHMMSS>Z/postgres.dump` 与 `data.tar.gz`（UTC，先传库、最后传数据目录）。桶只写不删、已有对象不能覆盖，所以每次运行一个新的时刻目录，同一天手动重跑也不会撞上。手动跑一次：

```bash
gcloud compute ssh "${XUANPU_VM_NAME:-xuanpu-test}" --tunnel-through-iap --zone=<可用区> \
  --command='sudo systemctl start xuanpu-backup.service && sudo journalctl -u xuanpu-backup.service -n 20 --no-pager'
gcloud storage ls "gs://${GCP_PROJECT}-xuanpu-backup/" 
```

实际输出（待补）：

```
（待补）
```

## 5. 恢复演练

在同一项目里再开一台（换名字、换域名，共用同一个备份桶与密钥），得到空库后恢复：

```bash
export XUANPU_VM_NAME=xuanpu-drill
export XUANPU_BACKUP=off   # 演练机不跑每晚备份，免得写进共用的桶
export XUANPU_DOMAIN=<演练用域名>
deploy/gcp/provision.sh
XUANPU_IMAGE=<镜像仓库> deploy/gcp/deploy.sh <版本>
gcloud compute ssh "${XUANPU_VM_NAME:-xuanpu-test}" --tunnel-through-iap --zone=<可用区> \
  --command='sudo /opt/xuanpu/gcp/restore.sh 2026-11-30 xuanpu-test'
```

日期按 UTC；那天有几次备份时用时刻最晚、且有 `data.tar.gz`（完整）的一次。第二个参数是备份来自哪台虚拟机（缺省 `xuanpu-test`）。没有传 `BUCKET` 时，`restore.sh` 读 `/etc/xuanpu/backup.env`（`deploy.sh` 已写入）。演练完 `gcloud compute instances delete "$XUANPU_VM_NAME"` 即可。

脚本下载两个对象，停平台、起数据库、`pg_restore --clean --if-exists`，旧数据目录改名留底后解开备份，`up -d`。缺日期、日期格式不对或找不到 `BUCKET` 时脚本以退出码 2 退出；那天没有完整的备份（列不到 `data.tar.gz`，会带上 gcloud 的原话）或下载下来的备份是空的则中止，不动数据库。

演练核对清单：

1. 主人能用原账号登录，数据在。
2. 沙盒真能用：跑「2. 部署」里 AppArmor 配置一段的两条核对命令，第一条打出 `xuanpu-platform`（不是 `docker-default`），第二条打出 `sandbox-isolated`。

实际输出（待补）：

```
（待补）
```

## 6. 密钥轮换

往对应密钥加新版本，再让虚拟机重渲染配置，只重启平台容器（不重启 docker 服务）：

```bash
printf '%s' "<新值>" | gcloud secrets versions add xuanpu-root-key-hash --data-file=- --project="$GCP_PROJECT"
gcloud compute ssh "${XUANPU_VM_NAME:-xuanpu-test}" --tunnel-through-iap --zone=<可用区> \
  --command='sudo systemctl restart xuanpu-config.service && cd /opt/xuanpu/docker && sudo docker compose restart platform'
```

主密钥不能直接换：配置里 `master_keys` 现在只有 `k1`，换值会让已加密的数据读不出来；要轮换先在平台里支持多把主密钥（`master_keys` 是字典），本篇不覆盖。数据库口令同理（`postgres_password` 与 `app_db_password` 都是），改它要连数据库一起改：`app_db_password` 改了之后再跑一次 `deploy.sh`，`ensure_app_role.sh` 会把角色的口令对齐。

实际输出（待补）：

```
（待补）
```

## 已知缺口

- 平台容器用的 AppArmor 配置在 Debian 12 上是 `deploy/gcp/files/xuanpu-platform.debian.apparmor`（AppArmor 3.0 的写法），和 Ubuntu 用的 `docker/xuanpu-platform.apparmor` 是两份，改一份要想着另一份；它在真实虚拟机上能否加载、bubblewrap 在它下面能否工作，要等部署与恢复演练跑过探针才算验过。
- 办公执行（L9）的 rootless Docker 按 `docker/install_office_executor.py` 另装，本篇不含。
- Caddy 的证书存在命名卷里，不进备份；重建虚拟机会重新签发。
- 对象存储第一版用本地盘（在数据目录里），随数据目录一起备份。
