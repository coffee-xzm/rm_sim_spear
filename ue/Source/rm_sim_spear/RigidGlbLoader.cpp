//
// Runtime GLB -> UStaticMesh loader.  See RigidGlbLoader.h for why this path
// exists instead of the editor importer.
//

#include "RigidGlbLoader.h"

#include "Engine/StaticMesh.h"
#include "Materials/Material.h"
#include "Materials/MaterialInstanceDynamic.h"
#include "Materials/MaterialInterface.h"
#include "MaterialDomain.h"
#include "MeshDescription.h"
#include "StaticMeshAttributes.h"
#include "UObject/Package.h"

THIRD_PARTY_INCLUDES_START
#define CGLTF_IMPLEMENTATION
#include "ThirdParty/cgltf/cgltf.h"
THIRD_PARTY_INCLUDES_END

namespace
{
    const cgltf_accessor* FindAttribute(const cgltf_primitive& Primitive, cgltf_attribute_type Type)
    {
        for (cgltf_size Index = 0; Index < Primitive.attributes_count; ++Index)
        {
            const cgltf_attribute& Attribute = Primitive.attributes[Index];
            if (Attribute.type == Type)
            {
                return Attribute.data;
            }
        }
        return nullptr;
    }

    UMaterialInterface* ResolveMaterial(const FString& MaterialPath)
    {
        if (!MaterialPath.IsEmpty())
        {
            // FindObject, not LoadObject: this runs on the game thread inside a
            // SPEAR transaction, and a synchronous package load here can stall
            // waiting for work that the blocked game thread is supposed to do.
            // The arena map already loads its own materials, so the requested
            // one is normally resident.
            if (UMaterialInterface* Found = FindObject<UMaterialInterface>(
                    FTopLevelAssetPath(MaterialPath)))
            {
                // A dark, low-reflectivity metal. The base's own material is
                // already dark; lifting the albedo a little keeps the robot
                // readable under the arena's fixed exposure while staying in
                // the same family. Unknown parameters are ignored by the
                // material instance, so this also works for plain materials.
                UMaterialInstanceDynamic* Dynamic = UMaterialInstanceDynamic::Create(
                    Found, GetTransientPackage());
                if (Dynamic != nullptr)
                {
                    Dynamic->SetVectorParameterValue(TEXT("BaseColorFactor"),
                                                     FLinearColor(0.06f, 0.06f, 0.065f, 1.0f));
                    Dynamic->SetScalarParameterValue(TEXT("MetallicFactor"), 0.6f);
                    return Dynamic;
                }
                return Found;
            }
            UE_LOG(LogTemp, Warning,
                   TEXT("RmSim rigid GLB: material %s is not resident; using default"),
                   *MaterialPath);
        }
        return UMaterial::GetDefaultMaterial(MD_Surface);
    }

    UStaticMesh* BuildStaticMesh(const cgltf_primitive& Primitive, UMaterialInterface* Material)
    {
        const cgltf_accessor* PositionAccessor = FindAttribute(Primitive, cgltf_attribute_type_position);
        const cgltf_accessor* NormalAccessor = FindAttribute(Primitive, cgltf_attribute_type_normal);
        if (PositionAccessor == nullptr || Primitive.indices == nullptr)
        {
            UE_LOG(LogTemp, Error, TEXT("RmSim rigid GLB: primitive has no POSITION or indices"));
            return nullptr;
        }

        const int32 VertexCount = static_cast<int32>(PositionAccessor->count);
        const int32 IndexCount = static_cast<int32>(Primitive.indices->count);
        if (VertexCount <= 0 || IndexCount < 3)
        {
            UE_LOG(LogTemp, Error, TEXT("RmSim rigid GLB: primitive is empty"));
            return nullptr;
        }

        FMeshDescription Description;
        FStaticMeshAttributes Attributes(Description);
        Attributes.Register();

        TVertexAttributesRef<FVector3f> Positions = Attributes.GetVertexPositions();
        TVertexInstanceAttributesRef<FVector3f> Normals = Attributes.GetVertexInstanceNormals();
        TVertexInstanceAttributesRef<FVector3f> Tangents = Attributes.GetVertexInstanceTangents();
        TVertexInstanceAttributesRef<float> BinormalSigns = Attributes.GetVertexInstanceBinormalSigns();
        TVertexInstanceAttributesRef<FVector2f> UVs = Attributes.GetVertexInstanceUVs();
        UVs.SetNumChannels(1);

        Description.ReserveNewVertices(VertexCount);
        Description.ReserveNewVertexInstances(IndexCount);
        Description.ReserveNewTriangles(IndexCount/3);

        TArray<FVertexID> VertexIDs;
        VertexIDs.SetNum(VertexCount);
        for (int32 VertexIndex = 0; VertexIndex < VertexCount; ++VertexIndex)
        {
            cgltf_float Position[3] = {0.0f, 0.0f, 0.0f};
            cgltf_accessor_read_float(PositionAccessor, VertexIndex, Position, 3);
            const FVertexID VertexID = Description.CreateVertex();
            // The GLB stores metres; UE works in centimetres. Interchange does
            // this with FMeshDescription::SetUniformScale, so the runtime path
            // has to apply the same 100x or the robot renders 100x too small.
            Positions[VertexID] = FVector3f(Position[0], Position[1], Position[2])*100.0f;
            VertexIDs[VertexIndex] = VertexID;
        }

        const FPolygonGroupID PolygonGroup = Description.CreatePolygonGroup();
        Attributes.GetPolygonGroupMaterialSlotNames()[PolygonGroup] = FName(TEXT("Default"));

        TArray<FVertexInstanceID> Triangle;
        Triangle.SetNum(3);
        for (int32 Corner = 0; Corner < IndexCount; ++Corner)
        {
            const cgltf_size VertexIndex = cgltf_accessor_read_index(Primitive.indices, Corner);
            if (VertexIndex >= static_cast<cgltf_size>(VertexCount))
            {
                UE_LOG(LogTemp, Error, TEXT("RmSim rigid GLB: index %llu out of range"),
                       static_cast<unsigned long long>(VertexIndex));
                return nullptr;
            }

            const FVertexInstanceID InstanceID = Description.CreateVertexInstance(VertexIDs[VertexIndex]);
            FVector3f Normal(0.0f, 0.0f, 1.0f);
            if (NormalAccessor != nullptr)
            {
                cgltf_float Value[3] = {0.0f, 0.0f, 1.0f};
                cgltf_accessor_read_float(NormalAccessor, VertexIndex, Value, 3);
                Normal = FVector3f(Value[0], Value[1], Value[2]);
            }
            Normals[InstanceID] = Normal;
            FVector3f Tangent = FVector3f::CrossProduct(Normal, FVector3f(0.0f, 0.0f, 1.0f));
            if (Tangent.SizeSquared() < 1.0e-6f)
            {
                Tangent = FVector3f::CrossProduct(Normal, FVector3f(0.0f, 1.0f, 0.0f));
            }
            Tangents[InstanceID] = Tangent.GetSafeNormal();
            BinormalSigns[InstanceID] = 1.0f;
            UVs.Set(InstanceID, 0, FVector2f(0.0f, 0.0f));
            Triangle[Corner % 3] = InstanceID;

            if (Corner % 3 == 2)
            {
                Description.CreateTriangle(PolygonGroup, MakeArrayView(Triangle));
            }
        }

        UStaticMesh* Mesh = NewObject<UStaticMesh>(GetTransientPackage(), NAME_None, RF_Transient);
        if (Mesh == nullptr)
        {
            return nullptr;
        }

        // The mesh is created outside the asset registry, so it has no package
        // to keep it alive. Rooting it lets the caller hold the raw pointer for
        // the lifetime of the run, which is exactly the per-run cache contract.
        Mesh->AddToRoot();
        Mesh->GetStaticMaterials().Add(FStaticMaterial(Material));

        UStaticMesh::FBuildMeshDescriptionsParams BuildParams;
        BuildParams.bFastBuild = true;
        BuildParams.bCommitMeshDescription = false;
        BuildParams.bBuildSimpleCollision = false;
        BuildParams.bMarkPackageDirty = false;
        if (!Mesh->BuildFromMeshDescriptions({&Description}, BuildParams))
        {
            UE_LOG(LogTemp, Error, TEXT("RmSim rigid GLB: BuildFromMeshDescriptions failed"));
            Mesh->RemoveFromRoot();
            return nullptr;
        }
        return Mesh;
    }

    FTransform NodeLocalTransform(const cgltf_node& Node)
    {
        FVector Translation = FVector::ZeroVector;
        FQuat Rotation = FQuat::Identity;
        if (Node.has_translation)
        {
            // Same metres -> centimetres conversion as the vertices.
            Translation = FVector(Node.translation[0], Node.translation[1], Node.translation[2])*100.0f;
        }
        if (Node.has_rotation)
        {
            Rotation = FQuat(Node.rotation[0], Node.rotation[1], Node.rotation[2], Node.rotation[3]);
        }
        return FTransform(Rotation, Translation);
    }

    bool ParseGlb(const FString& GlbPath, cgltf_data*& OutData)
    {
        const FTCHARToUTF8 GlbPathUtf8(*GlbPath);
        cgltf_options Options = {};
        OutData = nullptr;
        if (cgltf_parse_file(&Options, GlbPathUtf8.Get(), &OutData) != cgltf_result_success)
        {
            UE_LOG(LogTemp, Error, TEXT("RmSim rigid GLB: cannot parse %s"), *GlbPath);
            return false;
        }
        if (cgltf_load_buffers(&Options, OutData, GlbPathUtf8.Get()) != cgltf_result_success)
        {
            UE_LOG(LogTemp, Error, TEXT("RmSim rigid GLB: cannot load buffers for %s"), *GlbPath);
            cgltf_free(OutData);
            OutData = nullptr;
            return false;
        }
        return true;
    }
}

URmSimRigidAsset* URmSimRigidGlbLibrary::LoadRigidGlb(const FString& GlbPath,
                                                     const FString& MaterialPath)
{
    cgltf_data* Data = nullptr;
    if (!ParseGlb(GlbPath, Data))
    {
        return nullptr;
    }

    UMaterialInterface* Material = ResolveMaterial(MaterialPath);
    const int32 NodeCount = static_cast<int32>(Data->nodes_count);

    TArray<int32> ParentIndices;
    ParentIndices.Init(INDEX_NONE, NodeCount);
    for (int32 NodeIndex = 0; NodeIndex < NodeCount; ++NodeIndex)
    {
        const cgltf_node& Node = Data->nodes[NodeIndex];
        for (cgltf_size ChildIndex = 0; ChildIndex < Node.children_count; ++ChildIndex)
        {
            const cgltf_node* Child = Node.children[ChildIndex];
            const int32 ChildArrayIndex = static_cast<int32>(Child - Data->nodes);
            if (ChildArrayIndex >= 0 && ChildArrayIndex < NodeCount)
            {
                ParentIndices[ChildArrayIndex] = NodeIndex;
            }
        }
    }

    TArray<FTransform> GlobalTransforms;
    GlobalTransforms.SetNum(NodeCount);
    TArray<bool> Resolved;
    Resolved.Init(false, NodeCount);
    TFunction<void(int32)> ResolveGlobal = [&](int32 NodeIndex)
    {
        if (Resolved[NodeIndex])
        {
            return;
        }
        // Mark first so a malformed cycle cannot recurse forever; the result
        // is then the local transform, which is what a cycle would mean.
        Resolved[NodeIndex] = true;
        const FTransform Local = NodeLocalTransform(Data->nodes[NodeIndex]);
        const int32 ParentIndex = ParentIndices[NodeIndex];
        if (ParentIndex == INDEX_NONE)
        {
            GlobalTransforms[NodeIndex] = Local;
        }
        else
        {
            ResolveGlobal(ParentIndex);
            // FTransform's A * B applies A first, then B: local, then parent.
            GlobalTransforms[NodeIndex] = Local * GlobalTransforms[ParentIndex];
        }
    };
    for (int32 NodeIndex = 0; NodeIndex < NodeCount; ++NodeIndex)
    {
        ResolveGlobal(NodeIndex);
    }

    UE_LOG(LogTemp, Display, TEXT("RmSim rigid GLB: parsed %s (%d nodes), material %s"),
           *GlbPath, NodeCount, *MaterialPath);
    URmSimRigidAsset* Asset = NewObject<URmSimRigidAsset>(GetTransientPackage(), NAME_None, RF_Transient);
    if (Asset == nullptr)
    {
        cgltf_free(Data);
        return nullptr;
    }
    Asset->AddToRoot();

    for (int32 NodeIndex = 0; NodeIndex < NodeCount; ++NodeIndex)
    {
        const cgltf_node& Node = Data->nodes[NodeIndex];
        if (Node.mesh == nullptr || Node.mesh->primitives_count == 0)
        {
            continue;
        }
        UE_LOG(LogTemp, Display, TEXT("RmSim rigid GLB: building node %d/%d"), NodeIndex + 1, NodeCount);
        UStaticMesh* Mesh = BuildStaticMesh(Node.mesh->primitives[0], Material);
        if (Mesh == nullptr)
        {
            continue;
        }
        const FString LinkName = Node.name != nullptr ? FString(UTF8_TO_TCHAR(Node.name)) : FString();
        const int32 ParentIndex = ParentIndices[NodeIndex];
        const FString ParentName = (ParentIndex != INDEX_NONE && Data->nodes[ParentIndex].name != nullptr)
            ? FString(UTF8_TO_TCHAR(Data->nodes[ParentIndex].name))
            : FString();
        Asset->LinkNames.Add(LinkName);
        Asset->ParentNames.Add(ParentName);
        Asset->Meshes.Add(Mesh);
        Asset->BindTransforms.Add(GlobalTransforms[NodeIndex]);
        Asset->Triangles += Mesh->GetNumTriangles(0);
    }

    UE_LOG(LogTemp, Display, TEXT("RmSim rigid GLB: built %d meshes, %d triangles"),
           Asset->Meshes.Num(), Asset->Triangles);
    cgltf_free(Data);
    if (Asset->Meshes.Num() == 0)
    {
        UE_LOG(LogTemp, Error, TEXT("RmSim rigid GLB: no link produced geometry in %s"), *GlbPath);
        Asset->RemoveFromRoot();
        return nullptr;
    }
    return Asset;
}
