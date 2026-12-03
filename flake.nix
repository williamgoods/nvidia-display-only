{
  description = "NVIDIA display-only 0.1.12: pinned Nix build orchestration for Intel macOS";

  inputs.nixpkgs.url = "https://channels.nixos.org/nixpkgs-26.05-darwin/nixexprs.tar.xz";

  outputs = { self, nixpkgs }:
    let
      systems = [ "x86_64-darwin" ];
      eachSystem = nixpkgs.lib.genAttrs systems;
      toolsFor = system:
        let
          pkgs = import nixpkgs { inherit system; };
          makeTool = command: pkgs.writeShellApplication {
            name = "nvd-${command}";
            runtimeInputs = with pkgs; [ bash python3 git coreutils findutils gnugrep gnused gawk gnumake patch ];
            text = ''
              exec ${pkgs.bash}/bin/bash ${./nix/driver.sh} ${command} "$@"
            '';
          };
        in nixpkgs.lib.genAttrs [ "doctor" "verify" "verify-nootedred" "joint-deps" "build" "build-nootedred" "build-joint" "foundation" "rebuild-kms" ] makeTool;
    in {
      packages = eachSystem (system:
        let tools = toolsFor system;
        in tools // { default = tools.build; });
      apps = eachSystem (system:
        let
          tools = toolsFor system;
          app = command: { type = "app"; program = "${tools.${command}}/bin/nvd-${command}"; };
        in (nixpkgs.lib.genAttrs (builtins.attrNames tools) app) // { default = app "build"; });
      devShells = eachSystem (system:
        let pkgs = import nixpkgs { inherit system; };
        in { default = pkgs.mkShellNoCC { packages = builtins.attrValues (toolsFor system); }; });
      checks = eachSystem (system:
        let pkgs = import nixpkgs { inherit system; };
        in {
          source-syntax = pkgs.runCommand "nvd-source-syntax" {
            nativeBuildInputs = [ pkgs.bash pkgs.python3 ];
          } ''
            bash -n ${./nix/driver.sh}
            python3 - ${self} <<'PY'
            import pathlib, sys
            root = pathlib.Path(sys.argv[1])
            for path in root.rglob('*.py'):
                compile(path.read_bytes(), str(path.relative_to(root)), 'exec')
            print('PASS: Python and Nix launcher shell syntax')
            PY
            touch "$out"
          '';
        });
    };
}
