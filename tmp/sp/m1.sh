cd /home/fox/projects/fate-wheel
git branch -a -vv | cat
echo ---- main log
git log --oneline -15 main | cat
echo ---- merge-base with feat/rebuild
git merge-base main feat/rebuild; git log --oneline feat/rebuild..main | wc -l; git log --oneline main..feat/rebuild | wc -l
echo ---- main tree top
git ls-tree --name-only main | cat
git ls-tree -r --name-only main | grep -E "^(src|setup|config)/" | head -80
