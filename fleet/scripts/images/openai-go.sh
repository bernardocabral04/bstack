    # The Codex base image's /usr/bin/go is a board game.
    curl -fsS --proto '=https' --max-time 180 -o go.tar.gz https://dl.google.com/go/go1.26.6.linux-amd64.tar.gz
    echo '708effb774be8237570d0add163225abbdfaf4fca28b2611df167beba4feef89  go.tar.gz' | sha256sum --check --quiet -
    tar -xzf go.tar.gz
    export GOROOT="$stage/go" PATH="$stage/go/bin:$PATH" GOTOOLCHAIN=local
