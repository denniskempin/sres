{
  description = "SRES development environment";

  inputs = {
    nixpkgs.url = "github:NixOS/nixpkgs/nixos-unstable";
  };

  outputs = { self, nixpkgs }:
    let
      supportedSystems = [
        "x86_64-linux"
        "aarch64-linux"
      ];
      forAllSystems = nixpkgs.lib.genAttrs supportedSystems;
    in
    {
      devShells = forAllSystems (system:
        let
          pkgs = nixpkgs.legacyPackages.${system};
          runtimeLibs = with pkgs; [
            alsa-lib
            libGL
            libx11
            libxcb
            libxcursor
            libxi
            libxkbcommon
            libxrandr
            mesa
            vulkan-loader
            wayland
          ];
        in
        {
          default = pkgs.mkShell {
            nativeBuildInputs = with pkgs; [
              cargo-deny
              cargo-nextest
              cargo-vet
              difftastic
              pkg-config
              rustup
              trunk
              xauth
              xvfb-run
              xz
            ];

            buildInputs = runtimeLibs;

            LD_LIBRARY_PATH = pkgs.lib.makeLibraryPath runtimeLibs;
            __EGL_VENDOR_LIBRARY_DIRS = "${pkgs.mesa}/share/glvnd/egl_vendor.d";
            LIBGL_DRIVERS_PATH = "${pkgs.mesa}/lib/dri";
          };
        });
    };
}
