//
// Build UStaticMesh objects at runtime from a rigid-link GLB produced by
// tools/build_robot.py.
//
// Why this exists: the importer path in tools/import_urdf_visuals.py writes
// .uasset files into the level, so every robot change means an editor session
// and a map cook.  UStaticMesh::BuildFromMeshDescriptions with bFastBuild=true
// is available in non-editor builds (StaticMesh.cpp checks exactly that), so a
// packaged or -game process can turn a plain file on disk into a renderable
// mesh.  The GLB carries the link-local vertices; the caller drives the link's
// world transform from MuJoCo, exactly like the imported-anchor path.
//

#pragma once

#include "CoreMinimal.h"
#include "Kismet/BlueprintFunctionLibrary.h"
#include "UObject/Object.h"

#include "RigidGlbLoader.generated.h"

class UMaterialInterface;
class UStaticMesh;

/**
 * One loaded rigid GLB: one mesh per link plus the bind transform the mesh was
 * authored at.  Returning the whole set lets the loader parse the file once
 * instead of once per link, which matters at 36 MB.
 */
UCLASS()
class URmSimRigidAsset : public UObject
{
    GENERATED_BODY()

public:
    UPROPERTY(BlueprintReadOnly, Category = "RmSim")
    TArray<FString> LinkNames;

    UPROPERTY(BlueprintReadOnly, Category = "RmSim")
    TArray<FString> ParentNames;

    UPROPERTY(BlueprintReadOnly, Category = "RmSim")
    TArray<UStaticMesh*> Meshes;

    /** Bind transform in UE centimetres, already composed down the link tree. */
    UPROPERTY(BlueprintReadOnly, Category = "RmSim")
    TArray<FTransform> BindTransforms;

    UPROPERTY(BlueprintReadOnly, Category = "RmSim")
    int32 Triangles = 0;
};

UCLASS()
class URmSimRigidGlbLibrary : public UBlueprintFunctionLibrary
{
    GENERATED_BODY()

public:
    /**
     * Parse ``GlbPath`` once and build every link mesh with ``MaterialPath``.
     * An empty or unloadable material path falls back to the engine default.
     * Meshes and the returned asset are rooted so they survive until process
     * exit, which is what a per-run asset cache needs.
     */
    UFUNCTION(BlueprintCallable, Category = "RmSim")
    static URmSimRigidAsset* LoadRigidGlb(const FString& GlbPath, const FString& MaterialPath);
};
