# Code signing policy

DogSC for Windows is an independently maintained port of [DogSC](https://github.com/laogou717/dogsc). This policy applies to the Windows project only.

## Signing status

The [Windows v0.4.5 installer](https://github.com/doiiaioiiiailphin-cmyk/DogSC-for-Windows/releases/tag/v0.4.5) was built locally and is **unsigned**. Its release notes list the SHA-256 checksum.

We are applying to the [SignPath Foundation](https://signpath.org/) open source program. The following attribution applies only to future releases approved and signed through that program.

> Free code signing provided by [SignPath.io](https://signpath.io/), certificate by [SignPath Foundation](https://signpath.org/).

## Build and approval

- [@doiiaioiiiailphin-cmyk](https://github.com/doiiaioiiiailphin-cmyk) maintains the Windows repository, reviews contributions and is responsible for approving signing requests.
- Release candidates for signing must come from the [Windows installer workflow](../.github/workflows/windows-build.yml) on GitHub-hosted runners. The workflow checks out the pinned upstream source and builds the Windows components and installer. It currently produces an unsigned build.
- Before requesting a signature, the maintainer reviews the source revision, build scripts, dependency changes and build output. Each signing request requires manual approval. The project will request signatures only for its own Windows artifacts.

See the [privacy policy](privacy.md) for local storage and optional network services.
