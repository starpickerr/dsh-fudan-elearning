# eLearning 开发与发布

从 `develop` 创建任务分支。获得合并推送或新版发布授权后，及时将已验收的变更同步到 `develop` 和 `main`。仅合并推送不等于授权发布。

发布新版本（含预发布）前，先将本次发布范围（含版本号和锁文件）合入并推送到两条分支。刷新远端，分别用 `git merge-base --is-ancestor <发布SHA> origin/develop` 和 `git merge-base --is-ancestor <发布SHA> origin/main` 核对同一验收提交已包含在两条分支中。任一不满足，不推发布标签、不公开 GitHub Release、不发布 npm。从通过核对的同一 SHA 打标签、构建与发布。
